// The backend writes some times as UTC without a zone ("2026-12-01T15:41:02"). `new Date()` reads those as local time, so a run that
// has just started looks hours old on any computer that is not on UTC. A time with no zone is UTC.
export function serverTime(iso: string): Date {
  return new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(iso) ? iso : `${iso}Z`)
}
