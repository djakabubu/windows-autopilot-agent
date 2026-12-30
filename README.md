# Windows Autopilot Agent

A Windows-only AI assistant for PowerShell administration and troubleshooting, available as a terminal CLI and an optional React desktop preview. It connects to OpenRouter and runs PowerShell commands only after local risk classification.

## Status

This project is an independent personal project and is not affiliated with Microsoft, OpenRouter, or any other vendor. AI-generated commands can be incorrect. The local risk checks are not a security boundary or a sandbox; inspect each command before approving it.

## Requirements

- Windows 10 or 11
- Python 3.9 or newer
- Windows PowerShell 5.1 or PowerShell 7 (`pwsh`)
- An OpenRouter API key

The CLI and desktop server use only the Python standard library. Node.js 20.19 or newer (or 22.12 or newer) is needed only to build the optional desktop UI.

## Quick start (PowerShell)

```powershell
# Set for this PowerShell session only; substitute your own key.
$env:OPENROUTER_API_KEY = 'your-openrouter-key'

# Run in the project directory.
py -3 windows_autopilot.py

# Or submit one request.
py -3 windows_autopilot.py "show free space on each drive"
```

Alternatively, run `windows_autopilot.cmd` from Command Prompt after setting the environment variable:

```bat
set OPENROUTER_API_KEY=your-openrouter-key
windows_autopilot.cmd
```

For persistent user-level configuration, set `OPENROUTER_API_KEY` in Windows Environment Variables. Avoid putting real credentials in source files, command history, screenshots, or issues. If a key is exposed, revoke and rotate it.

## Behavior and safety

- Every command is classified locally as `SAFE`, `CAUTION`, or `DANGEROUS`.
- Commands not confidently recognized as harmless ask for confirmation.
- Output sent to the model is truncated and passed through best-effort secret redaction.
- Each action executes in a new PowerShell process; shell variables and location do not persist between actions. Use `:cd` to change the working directory.
- `:autopilot` disables confirmation prompts. Use only when you understand and accept the risk.
- This tool executes commands on your computer. Review proposed actions, back up important data, and do not treat its risk rules as a substitute for security controls.

## Screen vision and computer control

Besides PowerShell, the agent can see the screen and drive the mouse and keyboard through dedicated actions (`"type": "computer"` in the JSON protocol):

| Kind | Operations | Local risk |
| --- | --- | --- |
| `screenshot` | capture all monitors (`monitor: 0`) or one monitor | `SAFE` |
| `mouse` | `move`, `path`, `click`, `drag`, `scroll` | `SAFE` for `move`/`path`, `CAUTION` otherwise |
| `keyboard` | `type`, `hotkey` | `CAUTION`; `DANGEROUS` for session-disrupting keys such as Alt+F4, Win+L, Ctrl+Alt+Del, or a bare Enter |
| `window` | `focus` | `SAFE` |

- Screenshots are captured with GDI (no external dependency), downscaled above 2.5 megapixels, and sent to the model as an image part. If the active model rejects images, the agent drops the image, tells the user, and continues with a textual note instead.
- Set `AGENT_VISION_MODEL` to use a separate model only when an image is in the conversation.
- Screenshots are saved to `%LOCALAPPDATA%\WindowsAutopilotAgent\screenshots` (last 40 kept) and shown in the chat.
- Capture fails while the session is locked or an RDP window is disconnected; the agent retries and reports the reason.
- Computer-control approvals are configured separately from shell approvals in Settings, with their own `SAFE`/`CAUTION`/`DANGEROUS` checkboxes.
- The model is instructed to use these actions instead of `SetCursorPos`, `SendKeys`, or `user32.dll` through PowerShell.

## Options

| Option | Purpose | Default |
| --- | --- | --- |
| `--model NAME` | OpenRouter model | `deepseek/deepseek-v4-flash-0731` |
| `--max-steps N` | Maximum steps for a task | `25` |
| `--timeout N` | Command timeout in seconds | `600` |
| `--no-color` | Disable terminal colors | Off |
| `--ascii-ui` | Use ASCII decorations | Auto in Command Prompt |
| `--version` | Print version | — |

Configuration environment variables: `OPENROUTER_API_KEY` (required), `OPENROUTER_BASE_URL`, `AGENT_MODEL`, `AGENT_VISION_MODEL`, `AGENT_MAX_STEPS`, `AGENT_COMMAND_TIMEOUT`, `AGENT_MAX_OUTPUT`, `AGENT_MAX_CONTEXT_MESSAGES`, `AGENT_MAX_COMMAND`, `AGENT_POWERSHELL`, `AGENT_ASCII_UI`, `AGENT_HTTP_REFERER`, `AGENT_X_TITLE`, `AGENT_NO_COLOR`, `AGENT_MODELS_CACHE_TTL` (catalog cache lifetime in seconds, default 6 hours), and `AGENT_MODELS_TIMEOUT` (catalog download timeout in seconds).

## Interactive commands

`:help`, `:status`, `:clear`, `:history`, `:history clear`, `:autopilot`, `:model NAME`, `:cd PATH`, and `:quit`.

Runtime history files are created beside the program and are intentionally ignored by Git.

## Optional desktop app (preview)

The desktop app uses a locally hosted React + TypeScript frontend in a Microsoft Edge app window. A hidden Python process serves the UI and a loopback-only API; the Python agent remains responsible for model requests, local risk assessment, command approval settings, and PowerShell execution. No Electron, WebView host, or extra Python package is used. The UI is branded as Winzi, uses the mascot SVG as a tightly cropped favicon, and renders chat messages with GitHub-flavored Markdown (raw HTML is disabled). History and settings are accessible above the mascot; transcripts are stored in browser local storage on this device.

1. Build the React UI (Node.js 20.19+ or 22.12+):

   ```powershell
   Push-Location ui
   npm ci
   npm run build
   Pop-Location
   ```

2. Configure `OPENROUTER_API_KEY` in the Windows user environment, then double-click `winzi.pyw`. It launches a hidden local Python server and opens the UI in an Edge app window unless autonomous mascot mode is already enabled. The launcher installs frontend packages only if needed and builds the UI if its build output is missing.

The desktop app is Windows-only and requires Python 3.9+ and Node.js only when the UI needs to be built. Microsoft Edge is used when installed; otherwise the default browser opens. The server listens only on `127.0.0.1:43127` and requires a local `Host`. In normal mode it shuts down a few seconds after the last app window closes; autonomous mode keeps it alive without windows. For development, run `python .\winzi.pyw --server` to keep the server alive, then open `http://127.0.0.1:43127/`. The app asks for confirmation for SAFE, CAUTION, and DANGEROUS commands by default. In Settings, users can choose which risk levels require approval; unchecked levels are executed automatically, including DANGEROUS if unchecked. The same choice exists separately for mouse, keyboard, and screen actions. The exact PowerShell text (or the computer action description), risk level, and rationale are displayed for actions that require approval. In Settings, the active model is chosen from the live OpenRouter catalog (`GET /api/models`, cached locally in `%LOCALAPPDATA%\WindowsAutopilotAgent\models_cache.json`): the selector has a search bar for name, provider or family, filters for provider, capabilities, free models and maximum input/output price, sorting by price, context length, provider or name, and shows input/output price per million tokens, context window and supported capabilities for each model. A manual model ID remains available; the chosen model is stored in `%LOCALAPPDATA%\WindowsAutopilotAgent\settings.json` and persists across restarts until changed. Chat transcripts are stored in browser local storage on this device and can be cleared from History. This preview has no installer yet. The CLI remains independently usable without the desktop dependencies.

### Main window look and themes

The main Winzi window has a modern, Fluent-inspired look: a soft warm light palette or a calm dark palette, rounded buttons and cards, subtle borders and shadows, and clear SVG icons instead of text symbols for **Cronologia**, **Impostazioni**, **Nuova chat**, **Invia**, **Stop** and closing panels. The sidebar and chat area are easier to tell apart, and user messages, replies, and confirmation cards have a clearer visual hierarchy.

To switch appearance, open **Settings → Aspetto** and choose **Passa al tema scuro** or **Passa al tema chiaro**. Your choice is saved on this device and applies the next time you open Winzi. Both themes use readable text contrast, and motion stays minimal if your system requests reduced motion.

The layout adapts when you resize the window. On narrow windows (760 px or less) the sidebar moves above the chat as a compact bar with **Cronologia** and **Impostazioni**, while the message box and **Invia** button stay in view; shorter windows also get tighter spacing. The floating mascot and the compact Tkinter chat keep their existing look and behavior: this visual refresh covers only the main window.

### Personality

Open **Settings → Personalità** to choose how Winzi speaks to you. Five ready-made styles are available:

- **Predefinita** – the way Winzi speaks today: direct and concise.
- **Bambini** – short sentences and simple words, with everyday examples for technical terms.
- **Insegnante passo passo** – explains one step at a time and shows **Avanti** when you need to read and confirm an explanation before the next action.
- **Amichevole** – warm and friendly, but still short.
- **Conciso** – just a few words and short lists.

You can also add your own style: give it a name and write a short description of how you want Winzi to talk. Custom styles can be selected, edited and deleted. When creating or editing a custom style, you can enable **Tutor passo passo** to use the same step-by-step **Avanti** flow as the teacher preset. If you delete the style currently in use, Winzi goes back to **Predefinita**. Up to 20 custom styles can be saved, with a name of up to 40 characters and a description of up to 2000 characters. Empty names, duplicate names and names of ready-made styles are refused with a clear message.

Your choice is saved on this device and applies to both the main window and the mascot chat from your next message. It stays selected when you close and reopen Winzi, and it cannot be changed while Winzi is working. The terminal CLI always uses the default style.

Most personalities change only the tone and language of Winzi's messages. The **Insegnante passo passo** preset, and custom profiles with **Tutor passo passo** enabled, also let you follow the task one step at a time: after an explanation that needs your confirmation, Winzi shows **Avanti** and waits before the next action. Internal steps, such as looking for an application, do not pause, and the final summary does not show **Avanti**. If the action also needs a risk approval, you press **Avanti** first and then approve or reject it. Stopping or cancelling the task closes the wait and does not run the pending action. The same **Avanti** button is available in the main window and compact chat, so the task can continue without the floating bubble. If the settings file is missing or unreadable, Winzi starts with **Predefinita**.

Before each screenshot the overlay hides and Winzi waits for it to disappear, so the mascot is not captured. After an approval, the action waits one second before it runs.

### Voice

Open **Settings → Voce** and turn on **Leggi ad alta voce i fumetti**. The setting is off by default and is saved on this device, so it stays as you left it after reopening Winzi.

Voice reading uses the voices installed in Windows 10/11 through Windows PowerShell. It is free, works offline, and needs no account or API key. An Italian voice is used when one is installed; otherwise Windows uses its default voice. If Windows PowerShell or a voice is unavailable, Winzi keeps working and shows or records the error.

With voice enabled, Winzi reads assistant messages, notices and errors in full, including text longer than the 320-character preview. It does not read commands, scripts, command output, technical reasons or internal reasoning, and it does not replay old messages when you enable the setting or reopen the app.

Messages are read one at a time in arrival order. Winzi can continue reasoning while the current message is being read. If another message arrives while one is still being read, Winzi waits only until that next message starts, not until it finishes. Use **Salta lettura** in the main window or in the mascot's compact chat to stop the current message and start the next one. Turning the setting off stops the current reading and clears the queue.

While Winzi is working, a small Clippy-style companion can appear on the desktop: the amber mascot floats in the corner (blinking, following the pointer with its gaze, and changing expression with the task state) and a speech bubble above it shows the current status and latest explanation.

The floating mascot appears when you minimize the main Winzi window, or when the window is closed in autonomous mode, so you never see two mascots at once. Restore the Winzi window and the mascot and its bubble disappear right away; anything that happened while the window was visible shows up the next time you minimize it. While Winzi stays minimized and has nothing to report, the mascot remains on the desktop and only the speech bubble goes away. The mascot also hides while a screenshot is taken and comes back when the capture ends.

### Interactive mascot and autonomous mode

You can use the mascot without opening the main Winzi window:

- **Double-click the mascot** to restore the existing Winzi window, or open one if none is open.
- **Single-click the mascot** to open its compact chat when chat is enabled. Write a request and press Enter or click **Invia**. You can stop the current activity with **Stop**, start a fresh conversation with **Nuova chat**, and approve or reject a proposed action directly in the chat.
- The mascot and its speech bubble show when Winzi is thinking, working, finished, stopped, or has a problem. The same conversation and activity state are available in the main Winzi window.
- Open **Settings → Mascotte** to choose the four options: enable the interactive mascot, use it as the main interface, show its chat, and keep it always on top.

**Autonomous mode** lets the mascot replace the main window for these supported tasks. Turning it on minimizes the main window; the next time you start Winzi, it does not open that window automatically. The local server stays running while autonomous mode is enabled. Double-click the mascot whenever you want the main window, and use **Esci** in the compact chat or **Esci da Winzi** in the mascot menu to close Winzi completely.

The compact chat is a separate Windows desktop window. The interactive overlay is also Windows-only; the main desktop preview and its requirements are described above.

The overlay runs as a separate process, never activates itself or takes focus away from the window being automated, and passes mouse input through except while asking for approval or **Avanti**. Approval requests can be accepted or rejected directly in the bubble; while a step is waiting, the bubble shows the **Avanti** button. If Windows cannot initialize the overlay, the desktop app continues to work and records the error in the local server log.

Server errors are recorded in `%LOCALAPPDATA%\WindowsAutopilotAgent\error.log`. Agent activity is recorded locally in `%LOCALAPPDATA%\WindowsAutopilotAgent\activity.log` as JSON Lines: prompts/replies, proposed PowerShell commands, approval decisions, command output and exit codes, plus server errors. Secrets matching the agent's redaction rules are masked; logs rotate at 5 MiB with one backup. The log is for inspection only and is not a replayable `.ps1` script. UI status and event checks run every 2 seconds.

## Development

Validate the Python engine and run the focused task-event tests with:

```powershell
python -m py_compile windows_autopilot.py desktop_backend.py desktop_server.py desktop_overlay.py computer_control.py winzi.pyw
python -m unittest discover -s tests
```

To develop the UI with Vite, run the Python API server and the React dev server in separate PowerShell terminals:

```powershell
# Terminal 1: API server (stays running until you stop it)
python .\run_gui.pyw --server

# Terminal 2
Push-Location ui
npm ci
npm run dev
Pop-Location
```

Vite proxies `/api` requests to the local Python server. For a production-style frontend build, run `npm ci` and `npm run build` from `ui`.

See [CONTRIBUTING.md](CONTRIBUTING.md) for contribution guidelines and [RELEASE_NOTES.md](RELEASE_NOTES.md) for release notes.

## License

MIT. See [LICENSE](LICENSE).
