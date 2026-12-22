# Privacy policy

Last updated: 21 December 2026

This policy describes releases of EVA that show a privacy and terms page during installation. Earlier releases, including version 0.1.0, may differ.

EVA is a provider-agnostic AI agent with a desktop-first design. It runs on your own computer and works with the AI models you choose. This page explains in plain language what EVA keeps, what it sends out, and what control you have. "We", "us" and "our" mean Othermind (othermind.tech), the publisher of EVA, together with the individuals who created, wrote or contribute to EVA, and the authors of EVA.

**In short:** your conversations, files, memory and settings stay on your computer. We do not collect them, and we do not run any analytics or crash reporting. EVA sends information out only to services you choose to use, such as the AI provider you connect. EVA can also act on your computer through AI models, so you use it at your own risk: see "Using EVA at your own risk" below.

## What EVA keeps on your computer

- **Your conversations and what EVA did in them**, including the tools it used and their results.
- **What EVA remembers about you**, such as facts you told it and notes it made while working.
- **Your files and projects**, including documents you add and files EVA creates for you.
- **Your settings, agents, daemons and usage history** (token counts and estimated costs).
- **Log files** for troubleshooting. They stay on your computer.
- **Your saved API keys and passwords for connected services.** These are kept in the Windows Credential Manager, not in a file. Your EVA account password is stored only as a one-way hash.

All of this is stored in EVA's data folder (`.eva` in your user folder) and in your workspace folder (by default a folder called `eva_workspace` in your user folder). EVA's local server listens only on your own computer unless you change that yourself.

## What EVA sends out, and to whom

EVA contacts other services only in these cases:

- **The AI provider you choose.** Each message you send goes to your chosen provider (for example Anthropic, OpenAI, Groq, Google or DeepSeek), together with the context EVA needs to answer: earlier messages, files you attach, and results of tools EVA used. When EVA uses a tool that reads a file, a web page or an image, what it reads can be part of what is sent. The provider's own privacy policy applies to what it receives. If you use a model that runs on your own computer, such as Ollama, your messages are not sent to an outside AI service.
- **Tools you use.** Web search sends your search words to public search engines. The search library EVA uses chooses which, and can include DuckDuckGo, Bing, Brave and Google. Fetching a web page contacts that page. MCP servers you connect receive whatever the tools you use with them send, and some, such as those started through `npx`, download and run programs from the internet when you turn them on. Hooks and scripts you write do whatever you write them to do.
- **Account balance.** If you save a key for DeepSeek, Moonshot (Kimi) or Ollama Cloud, EVA asks that provider for your remaining credit, using your key.
- **A second opinion on risk (optional, off by default).** If you turn it on, details of an action are sent to the model or service you choose, with secrets hidden.
- **Updates.** The installed app checks GitHub for a newer version, and downloads it if there is one. It installs only when you choose to. Like any web request, this lets GitHub see your internet address.
- **A public price list.** EVA downloads a public list of AI model prices and abilities from GitHub. Nothing about you is sent in it, beyond what any web request reveals.
- **Images in replies.** If a reply includes an image from a web address, EVA loads it from there, as a web page would.

EVA's document search and token counting run on your computer, using files that come with EVA.

**Other companies' services have their own rules.** AI providers, search engines, MCP servers and the other services you connect are run by other companies. EVA is not their partner or their agent, and we have no contract with them on your behalf. What they keep, who can see it, and whether they use what you send to train or improve their models or services is decided by them, and it can differ between providers, plans and settings. When you add a provider's key or turn a service on, you choose to use it, and your use is governed by that service's own terms and privacy policy, which you agree to with them directly and must follow. Read them before you send anything private or confidential. We are not responsible for what those services do with your data. If you need your data kept out of training, check the provider's settings, choose a provider that offers that, or use a model that runs on your own computer, such as Ollama.

## What we do not collect

EVA does not send your conversations, files, memory, settings, logs or keys to us. EVA has no analytics, no usage statistics, no advertising and no crash reporting, and we have no account system or server that receives your data. The only information we receive is what you choose to send us: if you email us, we receive your email address and your message, and we use them only to reply to you, and keep them only as long as we need to. We do not sell your information.

## Your choices

- **See your data.** It is in files in EVA's data folder and your workspace folder, which you can open in File Explorer. The Storage and cleanup screen shows where the space goes.
- **Export.** You can export any conversation as JSON, Markdown or plain text.
- **Delete.** You can delete a conversation, clear what EVA remembers about you, remove a saved key, or clear working files in Storage and cleanup. Items EVA cleans up wait in the Trash for 7 days before they are removed. Uninstalling EVA offers two checkboxes: delete EVA's data, and delete your saved keys and credentials. Your workspace folder is not removed by the uninstaller, so delete it yourself if you want it gone.
- **Automatic clean-up.** EVA removes log files after 30 days, moves the working files of chats you have not used for 90 days to the Trash, and keeps the fine detail of past runs for 90 days. Everything else stays until you delete it.
- **Your rights.** Laws in some places, such as the EU, the UK and California, give you rights over personal data held about you, such as access, correction and deletion. Because we hold none of your data, there is nothing for us to give, correct or delete: you can do all of it yourself, as described above. For data held by an AI provider or another service you use, contact that service.
- **Choose your provider.** You decide which AI provider gets your messages, and you can switch or stop at any time.

## How we protect your data

Your saved keys are kept in the Windows Credential Manager, not in a file. Your EVA account password is stored only as a one-way hash. By default EVA's local server accepts connections only from your own computer and requires you to sign in. EVA hides your provider keys from the programs it starts and masks them in its own records. No system is perfectly secure, and we cannot guarantee that your data will never be lost, exposed or misused.

## Using EVA at your own risk

By installing or using EVA, and by clicking "I Agree" on the installer's terms page where it is shown, you agree to this section. If you do not agree, do not install or use EVA. You also confirm that you are at least 13 years old, or the minimum age that the law where you live sets for using a service like this if that age is lower.

**How EVA works.** EVA is a harness. It connects AI models, which are made by other companies, to tools that EVA provides. Those tools let a model read, create, change and delete files, run commands, browse the web and use services you connect, and do all of this automatically, including on a schedule, while you are away, and without asking you first if you choose settings such as Trust mode or Keep going. That is what makes EVA useful, and it is also what makes it risky: an AI model can make mistakes, misunderstand you, or be misled by what it reads, and some actions cannot be undone, including the loss of files and data.

**AI output can be wrong.** An AI model can state things that are false, incomplete or out of date, and can produce content you find inappropriate or that infringes someone's rights. You must evaluate the accuracy and safety of everything an AI model tells you or does, including by reviewing it yourself, before you rely on it. EVA does not give professional advice, such as medical, legal or financial advice, and you must not rely on it for decisions that could harm you or others without checking with a qualified person.

**What EVA does to help.** EVA offers approvals, a risk check, protected files, limits on what tools may do, and a way to rewind a conversation and restore files. These reduce the risk but do not remove it, and they do not catch everything. We do not promise that they will prevent any particular action or loss.

**Lawful and responsible use.** You agree to use EVA only for lawful purposes and in line with all laws, rules and restrictions that apply to you, including export controls and sanctions, privacy, copyright, and the rules of your workplace or school, and with the terms of the AI providers and other services you connect. You agree not to use EVA to harm others, to break the law, or to reach systems or data you have no permission to use. You agree not to use EVA where a failure could cause death, injury or serious damage, such as in medical, emergency, transport or safety-critical systems.

**Your computer, your data, your responsibility.** EVA acts on your computer, files and accounts, with your permissions. You are responsible for what you ask EVA to do, for the content and files you give it, for the tools, scripts, servers and settings you set up or approve, for how you use what it produces, and for keeping backups of anything you cannot afford to lose. You are also responsible for what you send to the AI providers and other services you connect, including other people's personal information and confidential material that you do not have the right to share. Any damage to your computer, or loss or corruption of your data, that results from using EVA is your responsibility.

**Services we do not control.** EVA relies on AI models, AI providers, search engines, MCP servers, scripts and other services that we do not make, control or monitor. We are not responsible for them, for what they do, say, collect, keep, use to train or improve their models, or charge, for whether they are available, accurate or lawful, or for their terms and privacy practices.

**No warranty.** EVA is provided "as is" and "as available", and you use it at your own risk. We give no promise or warranty of any kind, whether express, implied or statutory, including any warranty of merchantability, fitness for a particular purpose, title, non-infringement, accuracy, reliability, availability or security, or that EVA will be free of errors, viruses or harmful code, will meet your needs, or will work with your computer or other software. We do not promise that EVA will be updated, supported, or continue to be offered.

**Exclusion of liability.** To the fullest extent the law allows, we, including Othermind, each individual who created, wrote or contributes to EVA, and the authors of EVA, together with our owners, employees, agents and successors, are not responsible or liable to you or to anyone else for any loss, damage, cost, expense or claim of any kind, whether direct, indirect, incidental, special, consequential, exemplary or punitive, that arises from or is connected with EVA or its use or your inability to use it. This includes:

- loss, corruption or deletion of data, files, conversations, settings or keys;
- loss of profits, income, savings, business or goodwill;
- damage to your computer, devices, accounts or other systems;
- anything done or not done by an AI model, tool, script, daemon, hook or connected server, including actions that ran automatically, that ran without asking you, or that you approved;
- charges and costs made by AI providers or other services;
- unauthorised access to, or disclosure of, your data or keys;
- decisions or actions you take based on what an AI model said or did;
- claims by other people about content EVA produced or what you did with it;
- delays, interruptions and errors.

This applies whatever the cause or legal theory, whether in contract, negligence or other tort, strict liability, statute or otherwise, and even if we were told it could happen.

**Indemnity.** You agree to defend, indemnify and hold harmless Othermind, each individual who created, wrote or contributes to EVA, and the authors of EVA, together with their owners, employees, agents and successors, from any claim, loss, liability, damage, cost or expense, including reasonable legal fees, that arises from your use of EVA, the content and instructions you give it, what it does at your direction, your breach of this section or of the law, or your violation of anyone else's rights. If the law does not allow this in full where you live, it applies as far as the law allows.

**If part of this does not apply.** If a part of this section cannot be enforced in a place, the rest still applies there, and the part that cannot be enforced applies to the greatest extent allowed there.

**Governing law.** This section, and your use of EVA, are governed by the laws of India. The courts of India have jurisdiction over any dispute about them. This does not take away any right you have under the mandatory consumer law of the place where you live.

**What this does not change.** Nothing here excludes or limits a responsibility that the law does not allow to be excluded or limited, for example liability for fraud, or for death or personal injury caused by negligence where the law does not allow it, or any rights you have by law as a consumer that cannot be waived. Where EVA is provided under an open-source licence, the warranty disclaimer and limit of liability in that licence apply as well.

## Children

EVA is a general-purpose tool and is not meant for children under 13, or under the minimum age that the law where they live sets for using a service like this, if that age is lower. We do not knowingly collect information from children, and EVA does not collect information from its users. AI providers set their own age rules, so check the terms of the provider you use.

## Changes to this policy

If we change how EVA handles data, we will update this page and the date at the top. The current version is always in the app, under Settings, About, and is published at the public project address, https://github.com/othermind-tech/eva.

## Contact

Questions about privacy, or to report inappropriate content produced by an AI model through EVA: `eva-support@othermind.tech`
