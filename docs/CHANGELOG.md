# EVA — Release Notes

---

## v0.1.1 · Beta · December 2026

### What's New

- **Upgrading from v0.1.0? Install over it and do not uninstall first** — the v0.1.0 uninstaller has a single box, ticked by default, that deletes your data and your saved API keys together. Running the new installer over your current copy keeps both.
- **The upgrade can take a while** — in our testing the installer sat on "Installing" for about 8 minutes. It has not hung, so let it finish.
- **Your data folder has moved** — EVA now keeps its data in `%USERPROFILE%\.eva`, not `%APPDATA%\EVA`. The first time the new version starts, it copies your database, your settings file, your conversations, the trash and your custom tools across once. It leaves the old folder untouched, so that folder also works as a backup. Logs and old backups are not copied. Your workspace folder does not move.
- **Conversations are kept as a separate record** — they are stored in `%USERPROFILE%\.eva\transcripts`, not inside the database. Older conversations are converted automatically the first time EVA starts. To back up everything, close EVA and copy both `%USERPROFILE%\.eva` and your workspace folder.
- **A rebuilt interface** — a new sidebar with a Chat | Projects switch, a searchable Settings window, a Capabilities page for tools, servers, skills, helpers, daemons, hooks and memory, light and dark themes, and your choice of accent colour.
- **Rewind and fork** — go back to before any message, put back the files EVA changed since, and undo that until your next message, or fork the conversation to try another approach.
- **A calmer conversation** — while EVA works, its steps fold into one live line, and you click it when you want the detail.
- **EVA can ask you questions** — it asks in a card with choices, and it can offer a separate job as a suggested task that you start with one click.
- **Watch your helpers and stop any of them** — a live checklist shows what EVA is doing, and each helper has its own thread and its own Stop button.
- **Keep going past the step limit** — let a long task continue with one click, or make that your default in Settings.
- **Safer actions** — EVA rates each action that changes something, asks first about high-risk ones whatever your approval mode, and asks before changing a project's rules. An optional second opinion on risk can come from a model or service you choose.
- **Daemons at clock times, and script daemons** — schedule a daemon for weekdays at 09:00 with a time zone, or run a saved script with no model at all. On Windows there is also a setting, Start EVA when I sign in, that starts EVA in the tray; it is off by default.
- **Storage and cleanup** — see where EVA's space goes, get warned before your disk fills up, and clear leftovers. Removed items wait in a Trash for 7 days.
- **Old chat folders are cleared, so check the Trash after upgrading** — a chat's working folder with no new message and no changed file for 90 days goes to the Trash and is deleted 7 days later. Chats in projects are never affected. If you have used EVA for a while, many folders can move on the first start. To get one back, restore it from the Trash within those 7 days.
- **A privacy policy you can read** — the privacy policy is in the app under Settings, About, and in the project's `docs` folder. The installer now shows a short privacy and terms page that you accept before installing.
- **A better uninstaller** — it has a page with two checkboxes, Delete EVA data and Delete saved API keys and credentials, so you can wipe your data and keep your keys, or the other way round. Updates never show it and never delete anything.
- **DeepSeek and Kimi as native providers** — with adjustable reasoning levels for DeepSeek and your account balance shown for DeepSeek, Moonshot (Kimi) and Ollama Cloud. OpenAI now uses its newer Responses interface by default.
- **Read-only built-in agents and skills, and a new critic** — turn a built-in default on or off or make a copy to edit freely, and a default you delete stays deleted through updates. New in this release are a critic agent and skills for adversarial review, debugging and pull-request review.
- **Safer updates** — EVA makes a checked copy of the database before an update changes it.
- **Fixes** — approving extra steps no longer breaks the next request, cleanup no longer deletes a moved chat's files, a daemon can no longer start twice at once, Windows notifications for approvals and questions arrive reliably, and a dropped live connection reconnects by itself.
- **Security updates** to Electron and other components.

---

## v0.1.0 · Beta · October 2026

### What's New

- **First public release** — EVA is open source under the Apache License 2.0. The installer is published on the project's GitHub Releases page with a SHA-256 checksum and a build provenance attestation.
- **Self-hosted fonts** — Inter and JetBrains Mono ship with the app, so EVA does not request fonts from Google.
- **Reproducible builds** — the backend is built from hash-locked dependency files, and renderer obfuscation is optional and off by default.
