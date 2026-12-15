"""Tell the owner's voice from everybody else's, piece by piece.

The Wyoming server transcribes one short piece at a time and knows nothing
about the recording it belongs to. So the owner is not found per recording:
their voice is learned once, as the voice that turns up most often across
many pieces, and afterwards every stretch of speech is compared with it.

Output (only when CALLNOTE_SPEAKERS=1 and the owner's voice is known):
one line per turn, starting with "[me] " or "[them] ". A stretch too short
to judge stays on the line before it.

Nothing that was said is written to disk: stats.jsonl holds numbers only.
"""
import json
import logging
import os
import threading
import time
import wave

import numpy as np
import sherpa_onnx

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(HERE, "speaker")
MODEL = os.path.join(DIR, "model.onnx")
OWNER = os.path.join(DIR, "owner.npy")
STATS = os.path.join(DIR, "stats.jsonl")
THRESHOLD_FILE = os.path.join(DIR, "threshold.txt")

MIN_SECONDS = 1.0  # shorter stretches do not carry enough voice to judge
WORD_GAP = 0.6  # a pause this long between words may be a change of speaker
ENROLL_AFTER = 600  # stretches heard before the owner's voice is fixed
SAME_VOICE = 0.55  # cosine similarity that joins a stretch to a known voice
DEFAULT_THRESHOLD = 0.4

_LOGGER = logging.getLogger("callnote.speakers")


class Speakers:
    def __init__(self) -> None:
        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=MODEL, num_threads=2, provider="cpu")
        self.extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
        self.emit = os.environ.get("CALLNOTE_SPEAKERS") == "1"
        self.lock = threading.Lock()
        self.owner = np.load(OWNER) if os.path.exists(OWNER) else None
        self.voices: list[np.ndarray] = []  # running sums, while learning
        self.counts: list[int] = []
        self.heard = 0
        self.calls = 0
        self.threshold = DEFAULT_THRESHOLD
        if os.path.exists(THRESHOLD_FILE):
            with open(THRESHOLD_FILE, encoding="utf-8") as f:
                self.threshold = float(f.read().strip())

    def _embed(self, samples: np.ndarray) -> np.ndarray | None:
        stream = self.extractor.create_stream()
        stream.accept_waveform(sample_rate=16000, waveform=samples)
        stream.input_finished()
        if not self.extractor.is_ready(stream):
            return None
        vec = np.asarray(self.extractor.compute(stream), dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm else None

    def _learn(self, vec: np.ndarray) -> None:
        """Group the voices heard so far; the biggest group becomes the owner."""
        best, best_sim = -1, SAME_VOICE
        for i, total in enumerate(self.voices):
            sim = float(vec @ (total / np.linalg.norm(total)))
            if sim >= best_sim:
                best, best_sim = i, sim
        if best < 0:
            if len(self.voices) < 400:
                self.voices.append(vec.copy())
                self.counts.append(1)
        else:
            self.voices[best] += vec
            self.counts[best] += 1
        self.heard += 1
        if self.heard >= ENROLL_AFTER:
            top = int(np.argmax(self.counts))
            ranked = sorted(self.counts, reverse=True)
            self._note({"enrolled": True, "heard": self.heard, "voices": len(self.counts), "top": ranked[:5]})
            # The owner must clearly lead: otherwise keep listening.
            if len(ranked) == 1 or ranked[0] >= 1.5 * ranked[1]:
                owner = self.voices[top] / np.linalg.norm(self.voices[top])
                np.save(OWNER, owner)
                self.owner = owner
                self.voices, self.counts = [], []
            else:
                self.heard = ENROLL_AFTER // 2

    def _note(self, row: dict) -> None:
        row["t"] = int(time.time())
        with open(STATS, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")

    def render(self, wav_path: str, segments: list) -> str:
        plain = " ".join(s.text.strip() for s in segments if s.text.strip())
        with wave.open(str(wav_path), "rb") as wav:
            rate, width, channels = wav.getframerate(), wav.getsampwidth(), wav.getnchannels()
            raw = wav.readframes(wav.getnframes())
        if rate != 16000 or width != 2 or channels != 1:
            return plain
        audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0

        units: list[list] = []  # [start, end, text]
        for seg in segments:
            words = getattr(seg, "words", None) or []
            if not words:
                if seg.text.strip():
                    units.append([seg.start, seg.end, seg.text.strip()])
                continue
            current = None
            for word in words:
                if current is not None and word.start - current[1] < WORD_GAP:
                    current[1] = word.end
                    current[2] += word.word
                else:
                    current = [word.start, word.end, word.word]
                    units.append(current)

        labels: list[str | None] = []
        sims: list[float] = []
        with self.lock:
            self.calls += 1
            if self.calls % 50 == 1:
                self._note({"calls": self.calls, "heard": self.heard, "voices": len(self.counts), "units": len(units)})
            for start, end, _text in units:
                label = None
                if end - start >= MIN_SECONDS:
                    piece = audio[max(0, int((start - 0.05) * rate)) : int((end + 0.05) * rate)]
                    vec = self._embed(piece) if len(piece) >= rate * MIN_SECONDS * 0.9 else None
                    if vec is not None:
                        if self.owner is None:
                            self._learn(vec)
                        else:
                            sim = float(vec @ self.owner)
                            sims.append(round(sim, 3))
                            label = "me" if sim >= self.threshold else "them"
                labels.append(label)
            if sims:
                self._note({"sims": sims})

        if not self.emit or self.owner is None or not any(labels):
            return plain
        lines: list[tuple[str | None, str]] = []
        for (_start, _end, text), label in zip(units, labels):
            text = text.strip()
            if not text:
                continue
            if lines and (label is None or label == lines[-1][0]):
                lines[-1] = (lines[-1][0], f"{lines[-1][1]} {text}")
            else:
                lines.append((label, text))
        return "\n".join(f"[{label}] {text}" if label else text for label, text in lines)


def install() -> None:
    """Make the Whisper transcriber of the Wyoming server report speakers."""
    from wyoming_faster_whisper.faster_whisper_handler import FasterWhisperTranscriber
    from wyoming_faster_whisper.languages import whisper_language

    speakers = Speakers()

    def transcribe(self, wav_path, language, beam_size=5, initial_prompt=None):
        kwargs = {
            "beam_size": beam_size,
            "language": whisper_language(language),
            "initial_prompt": initial_prompt,
            "vad_filter": self.vad_filter,
            "vad_parameters": self.vad_parameters,
            "word_timestamps": True,
        }
        if self.task:
            kwargs["task"] = self.task
        found, _info = self.model.transcribe(str(wav_path), **kwargs)
        kept = list(self._keep_confident(found))
        try:
            return speakers.render(wav_path, kept)
        except Exception as err:  # never lose a transcript over the speaker step
            _LOGGER.warning("speaker step failed: %s", type(err).__name__)
            return " ".join(s.text.strip() for s in kept if s.text.strip())

    FasterWhisperTranscriber.transcribe = transcribe
