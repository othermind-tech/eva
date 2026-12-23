# What are Subagents?

A subagent is a specialised AI agent you configure to handle a specific type of task — code review, research, git operations, testing, deployment, and so on. When EVA is working on a complex task in Plan mode, it can break that task into subtasks and delegate each one to the right specialist. Multiple subagents can run at the same time. The orchestrating agent collects all their results and assembles the final answer.

A task that would take a single agent many sequential steps can instead be decomposed, parallelised across specialists, and completed in a fraction of the time.

---

## How subagents work

The orchestrating agent — EVA in Plan mode — analyses the task and decides how to decompose it. Each subtask is handed to a subagent along with a description of what it needs to accomplish and any relevant context. The subagent runs its own independent reasoning loop, calls its own tools, and returns a result.

Each subagent starts fresh: it has no memory of the current conversation and no awareness of what other subagents are doing in parallel. It knows only what the orchestrator explicitly passes to it. This isolation is intentional — it keeps each specialist focused and prevents context bleed between workstreams.

Each helper's work is visible while it happens, not after. The conversation shows one line per delegation — *"Delegated to scribe · deepseek-flash · done · 1.8s"* — and the **Run** tab has a **Subagents** card listing every helper with its model, duration and state; open one to read its thread. See [Watching and stopping helpers](#watching-and-stopping-helpers).

**Single-agent delegation (`delegate_to_agent`) is available in both chat and Plan mode.** In chat mode, EVA can hand off a specific sub-task to a named subagent and incorporate its result without switching to Plan mode. Multi-agent orchestration — parallel delegation and coordinated workflows — requires Plan mode.

---

## How EVA splits and parallelises work

The orchestrator has three delegation modes, each suited to a different class of task.

### Sequential delegation — one agent, one task

The simplest mode: hand a single subtask to a single named agent and wait for its result before continuing. Use this when the output of one agent is needed as input to the next.

> *"Review this code"* → code-review-agent → result fed into orchestrator → next step

A delegation can also run **in the background**: the subagent works on its own and the call returns straight away, so the orchestrator can carry on — or pause the whole task and resume automatically when the subagent finishes. Background subagents appear in the [Activity tab](../02-conversations/07-activity-and-preview.md) while they run.

### Parallel delegation — multiple agents simultaneously

The orchestrator can dispatch multiple agents at the same time. All agents start concurrently; the total wall-clock time is equal to the slowest agent, not the sum of all of them. This is the primary mechanism for accelerating complex tasks.

> *"Analyse the codebase and research best practices simultaneously"*  
> → file-system-analyst + deep-research running in parallel → both results collected → orchestrator continues

Each helper has its **own scratch folder** (a temporary working folder). A helper that produces something long — a report, a dataset — writes it there as a file and hands back the path and format, instead of pasting it all, and the orchestrator reads the file. The orchestrator can also read the scratch folders of the helpers it started.

### Coordinated workflow — multi-phase, LLM-planned

For the most complex tasks, the orchestrator can invoke a coordinator that plans the entire workflow automatically. Given a high-level goal and the list of available agents, the coordinator:

1. Analyses the goal and decides which agents to use
2. Groups them into phases — determining which phases can run in parallel and which must run in sequence
3. Executes each phase, passing the outputs of each phase as context to the next
4. Synthesises all phase results into a single coherent final answer

This produces a fully planned multi-agent pipeline from a single high-level goal, without the orchestrator needing to manually specify each step.

The coordinator prefers agents you already have. But when the goal needs a specialisation none of them cover — say a poet and a networking explainer, with only a research agent registered — it can invent temporary agents for the plan, each with its own persona and instructions. They exist only for that plan, exactly like the dynamic subagents described below. Because the plan is produced in one step with no chance for you to review it first, the number of new agents it may invent in a single plan is capped (three by default; see the [Configuration Reference](../15-configuration/01-configuration-reference.md)).

There are also two fast-path strategies that skip the planning step: **parallel** (all agents run at once on the same goal) and **sequential** (agents chain outputs one into the next, pipeline-style).

**What you see in the conversation:** the coordinator appears as a single muted summary line — for example, `Coordinated 2 phases · 5/6` — rather than a bordered card, matching how EVA renders every other internal-process block. Click it to expand the full phase breakdown: each phase with its strategy label, each agent's result with a success or failure indicator, and the coordinator's synthesis at the bottom. This is distinct from individual subagent activity rows, which appear below the coordinator's line as their own collapsed entries.

---

### A worked example

**Task:** *"Review our API codebase, write tests for any gaps, document the endpoints, and check for security issues."*

The orchestrator decomposes this into four independent workstreams and runs them in parallel:

| Agent | Task |
|-------|------|
| code-review-agent | Review the API files for correctness and quality issues |
| security-reviewer | Audit for vulnerabilities and produce a findings report |
| testing-agent | Write tests for untested endpoints |
| documentation-writer | Generate API reference documentation from the source |

All four run simultaneously. The orchestrator collects all four results, synthesises them into a unified summary, and presents the final report — in the time it would have taken to do one of those tasks sequentially.

---

## Registered and dynamic subagents

There are two ways a subagent can come into existence.

**Registered subagents** are configured in advance through **Capabilities → Sub-agents**. They have a saved name, description, system prompt, tool whitelist, and step budget. When the orchestrator delegates to a registered agent, it looks up that configuration by name and uses it exactly as defined. These are the agents you create, tune, and reuse.

**Dynamic subagents** are created on-the-fly by the orchestrator when a task calls for a specialisation that has no pre-configured agent. The orchestrator defines the agent's persona, tool list, and step budget inline, spawns it for that one task, and it disappears when done. You do not set these up — they emerge from the model's judgment about what the task requires.

Dynamic subagents are useful when a PEV task is sufficiently unusual that no pre-built specialist fits. Registered subagents are preferable for routine tasks: they are consistent, documented, and tunable.

---

## Watching and stopping helpers

While helpers work, open the **Run** tab (the **Run** button in the top bar). The **Subagents** card covers the whole chat:

- **Active** — helpers running now, with elapsed time, the tool each is using, and a **Stop** button.
- **This run** — what the latest run's helpers finished.
- **Earlier** — older runs, collapsed, newest first (**Load more** for a long chat).

Open any row to read that helper's thread: what it said, the tools it called, results (**failed** is written in words), errors and its own checklist. A helper that delegates further shows indented; nesting is limited to **three levels**.

**Stopping one helper.** **Stop** ends just that helper — the run continues, and the orchestrator is told *"Stopped by the user before it finished"*, then carries on or re-plans. An optional **reason** (up to 500 characters) can be sent with the stop, and the model sees it. After you stop a helper, a call that would start another helper **asks first** (*Start a helper again?*) — answering **Don't allow** doesn't stop the run. A helper cut off by a restart or crash reads *interrupted*.

**Background helpers** keep running after the run's reply ends and stay under **Active**. If one needs your approval, or has a question, an alert names it and has **Review**. When a background helper finishes, it reports its final answer back to the chat that started it.

**Checked answers.** When EVA needs a helper's answer in a precise shape — a list of findings with fixed fields, say — it can give the helper an **answer format** (a JSON schema). EVA checks the answer against it; if it doesn't match, the helper is asked once more, with the errors listed. A background helper can't be given a format.

---

## Configuration

Each registered subagent has the following settings:

| Setting | What it controls |
|---------|-----------------|
| **Name** | Unique identifier (lowercase, numbers, hyphens, underscores). The orchestrator refers to the agent by this name. Cannot be changed after creation. |
| **Description** | What this agent is for. Helps the orchestrator choose the right agent for a subtask. |
| **System prompt** | The agent's persona, instructions, and operating constraints. This is where the specialisation is defined. An **Enhance** button next to the field expands a rough draft into a fuller prompt using AI — available whenever a provider is configured. |
| **Provider** | Which AI provider this agent uses. Leave blank to inherit from your current session. |
| **Model** | Which model this agent uses. Leave blank to inherit from your current session. |
| **Max steps** | Maximum reasoning iterations (1–20). A focused task like code review needs fewer; deep research or implementation needs more. |
| **Tools** | Which tools this agent can use. Leave empty to give it access to all your enabled tools. Set a specific list to restrict it to only what it needs. |
| **MCP servers** | Which MCP servers this agent can connect to. Leave empty to inherit all configured servers. |
| **Project** | Limit this agent to a specific project. A project-scoped agent is only available in conversations within that project. Leave blank for a globally available agent. |

---

## Built-in agents

EVA includes fourteen built-in agents covering the most common task types: research, coding, code review, testing, git operations, documentation, security review, data analysis, error diagnosis, filesystem exploration, deployment, self-improvement, running skills, and adversarial review (the **critic**). These are available immediately — no setup required.

Built-in agents arrive as **EVA's defaults** and are marked **default** in the list. A default is **read-only** — you don't edit its prompt or tools — but you can:

- **Turn it on or off.** A turned-off default can't be delegated to.
- **Change its model, provider and step limit.** **Restore EVA's version** clears those choices (and the on/off setting).
- **Make a copy** of your own to change everything else. The copy is a custom agent — every field, including the tool list, is editable. A copy's name can't start with `eva-` or match a default's name.
- **Delete it.** A deleted default **stays deleted** when EVA updates. Find it under **Deleted defaults** at the bottom of the list and press **Restore** to bring it back.

If you had edited a built-in agent in an earlier version, that edited version is kept as your own copy (named `<name>-edited`) and EVA's original is put back as the default.

See [Built-in Agents](02-built-in-agents.md) for a description of each one.

---

## Project scoping

Subagents can be scoped to a specific project. A project-scoped agent is only available in conversations within that project and does not appear in the global list — it is visible and managed from the project's **Agents** section.

Built-in agents are always available regardless of project — they cannot be project-scoped. Custom agents are global by default; you can assign them to a project when you create or edit them.

If you try to assign a built-in agent to a project, EVA will offer to clone it first. The clone becomes the project-scoped agent; the original built-in continues to exist globally, unchanged.

---

## Managing subagents

**Capabilities → Sub-agents** (account menu → Capabilities) lists your global agents in two sections: EVA's default agents and My custom agents. Project-scoped custom agents appear only in their project's **Agents** section.

**Creating an agent** — click **New** to open the creation form. Fill in the name (permanent), system prompt, and any other fields you want to configure. Fields left empty inherit sensible defaults.

**Or just ask EVA** — in any conversation, tell EVA what you want: *"Create a subagent that reviews pull requests for security issues, using only read-only git and file tools."* EVA gathers the details it needs, shows you the full draft configuration, and saves it only after you confirm. The same conversational path also works for editing an existing agent (EVA reads its current configuration first, then applies just the changes you asked for) and for deleting one.

**Editing an agent** — click any agent card to open its detail view. All fields except the name are editable. Changes take effect immediately for subsequent tasks.

**Cloning** — available on any agent. Creates a new custom agent pre-populated with the source agent's configuration. Give it a new name and the clone is immediately editable and usable.

**Restoring EVA's version** — available on default agents. Clears the model, provider, step limit and on/off choices you set on it.

**Deleting** — available on any agent. Custom agents are removed for good; a default is removed too but stays deleted through updates, and can be restored under **Deleted defaults**.

**Bringing defaults up to date** — the **Sync defaults** button checks EVA's built-in agents against the latest definitions. A default you deleted stays deleted.

You can search agents by name or description.

---

> **Next:** [Built-in Agents](02-built-in-agents.md) — the fourteen specialised agents included with EVA.
