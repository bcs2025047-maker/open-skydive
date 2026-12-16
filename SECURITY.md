# Security & Privacy Model

Open-Skydive enforces local privacy controls before any data leaves your machine:

1. **Deny-First Window Allowlist:** Only explicitly approved window handles are captured. Focus shifts to blocked or unapproved windows immediately pause capture.
2. **Pre-Flight Password Blackout:** Windows UI Automation detects `IsPassword` and sensitive fields and paints solid black boxes over those coordinates locally prior to encoding.
3. **Secret & PII Text Scrubbing:** Regex filters redact API keys, JWTs, card numbers, and OTPs from extracted accessibility text.
4. **Verifiable Local Audit Log:** Every outgoing JPEG frame and JSON payload is saved to `audit_log/` (excluded from Git) for independent inspection.
5. **Human-in-the-Loop Safety Gate & Kill Switch:** Destructive actions require explicit Approve/Deny confirmation, and double-tapping `Esc` halts execution globally.

> **Free Cloud API Notice:** When using free-tier cloud APIs (such as Google AI Studio free tier), providers may log submitted data to improve models. Never allowlist windows containing real credentials or personal financial data; use Windows Sandbox or the local Ollama mode for sensitive workflows.