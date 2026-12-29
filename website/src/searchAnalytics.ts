export type SearchFailureReason =
  | 'network_error'
  | 'timeout'
  | 'rate_limited'
  | 'service_unavailable'
  | 'invalid_input'
  | 'server_error'
  | 'unexpected_response'
  | 'results_load_error'
  | 'unknown';

interface SearchAttemptBase {
  durationMs: number;
  datasetDate: string | null;
}
export type SearchAttempt = SearchAttemptBase &
  (
    | {outcome: 'results_shown'; degrees: number; pathsReturned: number; failureReason?: never}
    | {outcome: 'no_path'; degrees: null; pathsReturned: 0; failureReason?: never}
    | {outcome: 'error'; failureReason: SearchFailureReason; degrees: null; pathsReturned: null}
  );

export class SearchError extends Error {
  constructor(
    readonly reason: SearchFailureReason,
    message: string
  ) {
    super(message);
  }
}

export function reportSearch(attempt: SearchAttempt): void {
  const script = document.getElementById('runbeacon');
  if (
    !(script instanceof HTMLScriptElement) ||
    location.origin !== script.dataset.origin ||
    !script.dataset.site
  )
    return;
  // The browser collector accepts scalar values only; missing data is omitted.
  const attrs: Record<string, string | number> = {
    outcome: attempt.outcome,
    // Run Beacon reserves durationMs for top-level span durations.
    searchDurationMs: Math.round(attempt.durationMs),
  };
  if (attempt.datasetDate !== null) attrs.datasetDate = attempt.datasetDate;
  if (attempt.degrees !== null) attrs.degrees = attempt.degrees;
  if (attempt.pathsReturned !== null) attrs.pathsReturned = attempt.pathsReturned;
  if (attempt.outcome === 'error') attrs.failureReason = attempt.failureReason;
  // The pageview SDK adds browser context. Send the allowlisted search event
  // directly so it stays independent of that SDK's initialization and context.
  void fetch(new URL('/api/v1/events', script.src), {
    method: 'POST',
    headers: {'Content-Type': 'text/plain'},
    body: JSON.stringify({site: script.dataset.site, events: [{name: 'search', attrs}]}),
    keepalive: true,
    credentials: 'omit',
    referrerPolicy: 'no-referrer',
  }).catch(() => undefined);
}
