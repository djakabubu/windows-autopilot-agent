# Release Notes

## Unreleased

- Add optional read-aloud voice for Winzi's speech bubbles using free Italian neural voices from Microsoft Edge Read Aloud (no API key or account, needs internet) with automatic fallback to the built-in offline Windows voices when the network or package is unavailable, a FIFO queue, a "Salta lettura" control in the main window, bubble and compact chat, and graceful handling of unavailable voices or engine errors.
- Improve readability of assistant responses in PowerShell by replacing bright magenta with white.
- Remove local conversation and model-selection history from the public project files.
- Document Windows setup, safe credential handling, limitations, and contribution/testing guidance.
- Add Windows Python compatibility checks in GitHub Actions.

## 1.0.0

- Initial Windows release of the PowerShell-based agent.
- Add OpenRouter streaming, local command-risk classification, confirmation prompts, secret redaction, session history, model selection, and interactive commands.
