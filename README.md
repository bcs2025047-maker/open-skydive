# Open-Skydive

An open-source, privacy-first, real-time voice and vision desktop assistant for Windows. Open-Skydive sees only explicitly allowlisted windows, redacts password/secret fields locally before any frame leaves your machine, grounds actions to Windows UI Automation (UIA) Set-of-Mark element IDs, and guards high-impact steps behind a fail-closed Safety Gate and global double-`Esc` kill switch.

## Key Features
- **Deny-First Privacy Shield (`src/privacy/`):** Never captures screen frames unless the active window matches your allowlist; masks UIA `IsPassword` fields and regex-matched secrets locally; writes transparent JSONL audit logs (`audit_log/`).
- **Set-of-Mark Visual Grounding (`src/grounding/`):** Combines Windows UIA control trees with numbered bounding overlays (`[1]`, `[2]`, ...) so models reference verified element IDs instead of guessing raw coordinates.
- **Safe OS Executor & Kill Switch (`src/control/`):** Classifies every action (`SAFE`, `CONFIRM`, `BLOCKED`), re-verifies foreground window focus immediately before input (preventing TOCTOU focus-steal clicks), launches allowlisted apps autonomously, and halts globally on double-`Esc`.
- **Click-Through Transparent HUD & Teach Mode (`src/overlay/`):** Signed Tkinter + Win32 overlay excluded from screen capture (`WDA_EXCLUDEFROMCAPTURE`) that highlights target controls in Teach Mode without moving your mouse and renders an Approve/Deny Safety Gate card.
- **Dual-Brain Architecture (`src/brain/`, `src/voice/`):**
  - **Cloud Real-Time (`--provider gemini`):** Bidirectional voice + screen streaming via Gemini Live API with Right-`Ctrl` / `F8` Push-to-Talk and WinMM-safe audio.
  - **100% Air-Gapped Local (`--provider local`):** Runs offline via Ollama (`qwen2.5vl:7b` / `qwen2.5:7b`), Faster-Whisper, and Windows SAPI.

## Quickstart (Windows 11)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
# Add your GEMINI_API_KEY in .env