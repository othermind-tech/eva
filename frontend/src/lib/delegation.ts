// A delegation is named by the pair (agent_name, parent_call_id): two delegations to the same agent in one run are two delegations, and a
// `tasks` list uses the same pair. `parent_call_id` is the id of the tool call that delegated; for `parallel_delegate` it is `<call id>#<position>`
// and for `coordinate` `<call id>#p<phase>.<position>`, so the delegating call is always the part before the `#`. An older backend sends no id.
export const laneKey = (agent: string, parentCallId?: string | null): string => `${agent}|${parentCallId ?? ''}`

/** The id of the tool call that delegated (the part before `#`), to match a delegation to the tool call row it belongs to. */
export const delegatingCallId = (parentCallId?: string | null): string | null => (parentCallId ? parentCallId.split('#')[0] : null)
