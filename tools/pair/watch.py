"""Show the training log as it grows. Closing this window does not stop the training."""
import sys, time
from pathlib import Path
log=Path(sys.argv[1]);print("Training progress. You can close this window, the training goes on.\n",flush=True);at=0;last=time.time()
while True:
    text=log.read_text(encoding="utf-8",errors="replace") if log.exists() else ""
    if len(text)>at: print(text[at:],end="",flush=True);at=len(text);last=time.time()
    elif time.time()-last>60: print(f"   still working, {time.strftime('%I:%M %p').lstrip('0')}",flush=True);last=time.time()
    if "## finished" in text: input("\nFinished. Press Enter to close.");break
    time.sleep(1)
