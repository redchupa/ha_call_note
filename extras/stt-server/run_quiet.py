"""Start the Wyoming Whisper server without writing recognised text to the log."""
import logging
import os
import runpy

for name in (
    "wyoming_faster_whisper.dispatch_handler",
    "wyoming_faster_whisper.handler",
    "wyoming_faster_whisper.faster_whisper_handler",
    "faster_whisper",
):
    logging.getLogger(name).setLevel(logging.WARNING)

if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "speaker", "model.onnx")):
    try:
        import speakers

        speakers.install()
    except Exception as err:  # the server must start even when the speaker step cannot
        logging.getLogger("callnote").warning("speaker step is off: %s", err)

runpy.run_module("wyoming_faster_whisper", run_name="__main__")
