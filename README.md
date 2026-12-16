# Open-Skydive

An open-source, Windows-native, privacy-first real-time voice-and-vision desktop automation agent.

## Key Features
- **Privacy Shield:** Deny-first window allowlist, UI Automation password redaction, PII regex scrubbing, and verifiable local `audit_log/`.
- **Hybrid UI Grounding:** Combines Windows UI Automation with Set-of-Mark (SoM) numbered overlays for high-accuracy clicks.
- **Token-Efficient Streaming:** NumPy frame-diff throttling and push-to-talk gating to stay comfortably within $0 free tiers.
- **Safety First:** Approve/Deny confirmation popup for risky actions + global double-`Esc` kill switch.
- **Teach & Act Modes:** Transparent click-through PyQt6 HUD for live visual annotations.

## Quickstart
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env