"""Keeps the Wyoming speech-to-text server running.

Starts the server, asks it every minute whether it still answers, and starts
it again when it has exited or has not answered five times in a row. Keeps
the PC from going to sleep while it runs (released when this process ends).
"""
import ctypes, json, os, socket, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "server.log")
PORT = 10300
ARGS = [os.path.join(HERE, ".venv", "Scripts", "python.exe"), "run_quiet.py",
        "--uri", f"tcp://0.0.0.0:{PORT}", "--model", "large-v3", "--language", "ko",
        "--device", "cuda", "--compute-type", "float16", "--beam-size", "5",
        "--data-dir", "data", "--download-dir", "data"]
MAX_LOG = 5 * 1024 * 1024


def note(text):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} supervisor: {text}\n")


def answers():
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=10) as s:
            s.settimeout(20)
            s.sendall((json.dumps({"type": "describe"}) + "\n").encode())
            return b'"info"' in s.recv(4096)
    except OSError:
        return False


def start():
    if os.path.exists(LOG) and os.path.getsize(LOG) > MAX_LOG:
        os.replace(LOG, LOG + ".1")
    note("starting the server")
    return subprocess.Popen(ARGS, cwd=HERE, stdout=open(LOG, "a"), stderr=subprocess.STDOUT)


EMBED = os.path.join(HERE, "embed_server.py")
EMBED_LOG = os.path.join(HERE, "embed.log")


def start_embed():
    """The embedding server for meaning search, when it is installed."""
    if not os.path.exists(EMBED):
        return None
    if os.path.exists(EMBED_LOG) and os.path.getsize(EMBED_LOG) > MAX_LOG:
        os.replace(EMBED_LOG, EMBED_LOG + ".1")
    env = dict(os.environ, HF_HOME=os.path.join(HERE, "hf"))
    return subprocess.Popen([ARGS[0], EMBED], cwd=HERE, env=env,
                            stdout=open(EMBED_LOG, "a"), stderr=subprocess.STDOUT)


def main():
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
    proc, started, misses, quick_exits = start(), time.time(), 0, 0
    embed, embed_at = start_embed(), time.time()
    while True:
        time.sleep(60)
        if embed is not None and embed.poll() is not None and time.time() - embed_at > 600:
            note(f"the embedding server exited with code {embed.returncode}; starting it again")
            embed, embed_at = start_embed(), time.time()
        if proc.poll() is not None:
            quick_exits = quick_exits + 1 if time.time() - started < 300 else 0
            note(f"the server exited with code {proc.returncode}")
            time.sleep(min(600, 30 * 2 ** min(quick_exits, 5)))  # do not spin on a broken setup
            proc, started, misses = start(), time.time(), 0
            continue
        if time.time() - started < 180:  # loading the model
            continue
        misses = 0 if answers() else misses + 1
        if misses >= 5:
            note("the server stopped answering; restarting it")
            # The venv launcher starts the real interpreter as a child: stop both.
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            proc.wait()
            proc, started, misses = start(), time.time(), 0


main()
