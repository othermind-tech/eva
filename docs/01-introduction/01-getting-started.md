# Getting Started

You have EVA installed and you are logged in. This guide walks you through the five things to configure before your first real conversation — in the order that makes most sense.

> **Supported platform:** EVA is built and tested for **Windows 10 and 11 (64-bit)**. Other platforms aren't supported yet.

New to the layout? [Finding Your Way Around](04-finding-your-way-around.md) is a one-page tour of the sidebar, the top bar and the panels.

---

## Opening Settings

Everything in this guide is in **Settings**. Click your name at the bottom of the sidebar (the **account menu**) and choose **Settings**. A window opens with a list of pages on the left and a **Search settings** box above it:

| Page | What it covers |
|------|---------------|
| **Account** | Your name, password, language, location and time zone |
| **Usage and cost** | Tokens and spend |
| **Appearance** | Theme, accent colour, density and text size |
| **Models and providers** | Which providers are ready, your default model, the fallback chain |
| **API keys** | Provider keys and the local Ollama address |
| **Behaviour** | How EVA plans, uses skills and reasons |
| **Permissions and safety** | When EVA asks first, how far it may go, what it must never touch |
| **Memory** | What EVA remembers between chats |
| **About** | Version, release notes, documentation, and in the Windows app a **Start EVA when I sign in** switch |

Settings **save automatically** — there is no Save button. A small *Saving…* / *Saved* note at the top of a page shows what is happening. Most settings on the Behaviour, Permissions and Memory pages are marked **New chats**: they set the default for chats you start from then on. The **modes button** beside the message box changes them for the conversation you are in.

---

## 1. Behaviour and permissions

Start here so EVA works the way you want before you add providers and start chatting.

### Behaviour

**Settings → Behaviour** sets how EVA approaches your messages.

**Agent mode**
Controls how EVA approaches your messages.

| Option | When to use |
|--------|-------------|
| **Auto** *(default)* | EVA decides — conversational mode for quick tasks, Plan-Execute-Verify for complex ones |
| **Chat** | Forces conversational mode. Good for quick Q&A where you don't need a structured plan |
| **Plan** | Forces Plan-Execute-Verify mode. EVA always generates a step plan before acting |

Leave this on **Auto** if you are unsure — EVA makes good decisions about which mode to use.

**Skill mode**
Whether EVA is aware of your skill library during executions.

| Option | Behaviour |
|--------|-----------|
| **Auto** *(default)* | EVA uses skills when relevant |
| **On** | Skills always loaded |
| **Off** | Skills ignored entirely |

**Reasoning level** — how much EVA thinks before answering. The control adapts to what the selected model supports: a level picker (Off / Minimal / Low / Medium / High / Xhigh) when the model supports several depths; an on/off switch when only that is meaningful; hidden entirely when the model has no reasoning capability. Some of the newest Claude models always reason and cannot be turned off — those show the picker without an Off option. The level is snapped to the nearest one the model supports if you switch to a model with a smaller range.

**Plan approval** — pause multi-step tasks so you can review, edit or reject the plan before EVA runs it. Off by default. See [Approvals](../02-conversations/04-approvals.md#plan-approval).

**Skip completed steps** — in multi-step tasks, skip a later step when an earlier one already did its work. On by default. See [Plan-Execute-Verify](../04-plan-execute-verify/01-what-is-pev.md).

**Step extensions** — how many times you can grant EVA more steps when it reaches its step limit (0 means EVA stops at the limit and gives its best answer).

**When a task reaches its step limit** — *Ask me* (the default) or *Keep going*. With Keep going, EVA passes the limit without asking, up to a safety ceiling of 300 tool calls per task. See [Approvals](../02-conversations/04-approvals.md#when-eva-reaches-its-step-limit).

### Permissions and safety

**Settings → Permissions and safety** decides when EVA asks before acting. The two controls to know first:

**Tool approval**

| Option | Behaviour |
|--------|-----------|
| **Auto** *(default)* | EVA doesn't ask before ordinary tool calls. It still asks about risky actions, protected files and changes outside your workspace |
| **Ask** | EVA asks before every tool call that changes something |
| **Trust** | EVA asks the first time it wants to change something in a conversation, then runs further ordinary calls in that conversation without asking |

Start with **Auto**. Move to **Ask** if you want more oversight while you are learning what EVA can do.

**Allowed authority**

| Option | What EVA can do |
|--------|----------------|
| **Read** | Read files, search the web, query documents — nothing is modified |
| **Mutating** | Can also write files, create items, send requests |
| **All** | Also allows destructive actions (delete, overwrite) |

Start with **Mutating**. Raise to **All** only when you explicitly need EVA to delete or overwrite things.

Also on this page: **Ask before risky actions**, **Protected files**, **Shell safety**, **PII redaction** and what happens to files **when you delete a conversation**. They are all explained on the [Approvals](../02-conversations/04-approvals.md) page; the defaults are sensible. PII redaction replaces emails, phone numbers, card numbers and similar in your messages with placeholders before they're stored or sent to a model. It is off by default — see [Privacy & Security](../16-appendix/02-privacy-and-security.md#redacting-personal-information).

### Memory

**Settings → Memory** has two switches, both recommended on for the best experience:

- **Chat memory** — EVA remembers facts about you across conversations.
- **Agent memory** — EVA keeps notes on what it learns while working, for the project the chat belongs to.

A third section, **Rewind**, chooses what a rewind does with facts EVA learned in the turns you rewind.

### Tools

Which tools EVA can use is under **Capabilities → Tools** (account menu → **Capabilities**). The list has three groups — **Default**, **Custom** and **MCP** — and a search bar. Built-in tools are always on — limit them with **Allowed authority** — while custom and MCP tools can each be switched **Allowed** or **Disabled**. A disabled tool is invisible to the model, not just restricted.

---

## 2. API keys

EVA needs at least one AI provider key to function. Keys are stored in Windows Credential Manager, your operating system's secure credential store — not in a file.

**To add a key:**

1. Open **Settings → API keys**
2. Under *Provider keys*, choose a **Provider** from the dropdown (providers that already have a key are marked *key saved*)
3. Paste your API key into the **API Key** field. Click **Save Key**
4. EVA checks the key against the provider and shows a green **Validated** badge if it was accepted

Keys are **write-only** — once saved, there is no way to read the key back. This is by design. You can remove a key at any time with **Remove key** on the same page.

**Which provider to start with?**

| Provider | Cost | Good starting point? |
|----------|------|---------------------|
| Groq | Free tier available | Yes — fast models, no upfront cost |
| Anthropic | Pay-per-token | Yes — Claude is EVA's recommended default |
| OpenAI | Pay-per-token | Yes — GPT-4o is a strong all-rounder |
| Ollama | Free (local) | Yes — if you want fully offline, no API cost |
| Ollama Cloud | Pay-per-token (affordable) | Yes — open-weight models (Llama, Qwen, DeepSeek) without local hardware |

If you are not sure, add a Groq key to get started without spending anything. You can always add more providers later — EVA also works with Google Gemini, DeepSeek, Mistral, xAI and a dozen more; see [Providers & Models](../13-providers/01-configuring-providers.md).

> **Keys take effect immediately** — no restart required.

---

## 3. Setting your provider and model

Once you have at least one key saved, choose which provider and model EVA should use by default.

1. Open **Settings → Models and providers**
2. The *Configured providers* section at the top shows every provider with its status: a green checkmark means ready to use, a key icon means a key is still needed, a warning mark means a key is saved but that service can't be used for chat — typically a key saved in an earlier version for a service that needs more than a single key, or hasn't been verified to work with EVA's tools (nothing is wrong with your key; see [Services EVA doesn't support for chat](../13-providers/01-configuring-providers.md#services-eva-doesnt-support-for-chat)) — and "local" labels appear on Ollama

Under *Default provider and model*:
- Choose your **Provider**. It lists only providers you can actually use. EVA loads the available models live from that provider
- Choose your **Model**. Capability badges appear below it — these show whether the model supports tool calls, vision, streaming, file uploads and reasoning

This becomes your default for all new conversations. You can still change the model for a single chat with the **model chip** beside the message box.

> If you try to send a message before this step is done, EVA stops you with a prompt to configure a provider first, rather than silently failing or guessing one on your behalf.

---

## 4. Fallback chain (optional)

The fallback chain is a list of backup providers EVA will try automatically if your primary provider fails — due to a rate limit, outage, or quota exhaustion.

Still on **Models and providers**, scroll to *Fallback chain*:

1. Click **Add Fallback**
2. Choose a provider and then a model for that row
3. Add as many fallback steps as you want, up to five — EVA tries them in order

A typical setup: primary Anthropic → fallback OpenAI → fallback Groq. If Anthropic hits a rate limit, EVA switches to OpenAI silently and continues. If OpenAI also fails, it moves to Groq.

If you only have one provider, skip this section and come back later.

---

## 5. Ollama (local models)

If you want to run models entirely on your machine with no API costs, EVA supports Ollama.

**Prerequisites:** [Ollama](https://ollama.com) must be installed and running on your machine, with at least one model pulled (e.g. `ollama pull llama3.2`).

**To configure:**

1. Open **Settings → API keys** and scroll to *Local models — Ollama*
2. The reachability note shows whether EVA can currently reach your Ollama server
3. If the default address (`http://localhost:11434`) is correct, save it — EVA will probe and confirm
4. If Ollama is running on a different host or port (e.g. in a Docker container), enter that address first, then save

Once saved, go to **Models and providers** and choose **Ollama** as your provider. EVA will load the models you have pulled locally.

> **Your messages stay on your machine** — Ollama is the only mode where no message content is sent to an external AI service. If data privacy is a priority, Ollama is the right choice. (Web search and other internet tools still reach the internet if you use them; see [Privacy & Security](../16-appendix/02-privacy-and-security.md#network-activity-what-eva-contacts-on-its-own).)

---

## You are ready

With your behaviour and permissions set, at least one provider key saved, and a provider and model selected, EVA is ready for your first conversation.

Start a new chat with **New chat** at the top of the sidebar. Type a message and press **Enter** (**Shift+Enter** starts a new line).

Building a web app? Turn on the Playwright browser in **Capabilities → MCP servers** and open the **Preview** panel from the top bar — EVA can then run your app and test it in a browser you can watch. See [Activity, Alerts and the Preview Pane](../02-conversations/07-activity-and-preview.md).

---

## Quitting EVA

There are two ways to quit EVA: the **×** at the right of EVA's own title bar, and **Quit EVA** in the menu of the tray icon. Either one checks first whether anything is still running, across every conversation and every daemon, not just what's currently open. If nothing is, EVA quits at once. If something's active, a **Task in Progress** prompt asks you to choose **Stop and Quit**, **Keep Running (minimize instead)** (EVA hides to the tray and carries on) or **Cancel** (stays open, nothing touched).

Closing the window another way — from the taskbar, or with **Alt+F4** — does *not* quit EVA: it hides to the system tray and keeps running, so daemons and background work continue. Click the tray icon, or **Open EVA** in its menu, to bring the window back.

Choosing **Stop and Quit** also stops every background process (such as a dev server EVA started) along with EVA itself — except any you've pinned to keep running from the [Activity tab](../02-conversations/07-activity-and-preview.md#running), which survive the quit untouched.

Only one copy of EVA can use your data at a time. Starting EVA again while it is already running — even when it is only in the tray — just brings the running window forward.

**Start EVA when I sign in.** In **Settings → About**, this switch (off by default) makes EVA start in the tray whenever you sign in to Windows, with no window or splash screen, so scheduled daemons can run without you opening the app. Daemons run only while EVA is running, so if EVA is not in the tray after you sign in, open it yourself. Click the tray icon to open the window.

---

> **Next:** [Finding Your Way Around](04-finding-your-way-around.md) — a one-page tour of the sidebar, top bar and panels.
