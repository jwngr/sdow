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
  if (location.origin !== 'https://www.sixdegreesofwikipedia.com') return;
  // The browser collector accepts scalar values only; missing data is omitted.
  const attrs: Record<string, string | number> = {
    outcome: attempt.outcome,
    durationMs: Math.round(attempt.durationMs),
  };
  if (attempt.datasetDate !== null) attrs.datasetDate = attempt.datasetDate;
  if (attempt.degrees !== null) attrs.degrees = attempt.degrees;
  if (attempt.pathsReturned !== null) attrs.pathsReturned = attempt.pathsReturned;
  if (attempt.outcome === 'error') attrs.failureReason = attempt.failureReason;
  // The pageview SDK adds browser context. Send the allowlisted search event
  // directly so it stays independent of that SDK's initialization and context.
  void fetch('https://runbeacon.dev/api/v1/events', {
    method: 'POST',
    headers: {'Content-Type': 'text/plain'},
    body: JSON.stringify({
      site: 'da9db9ca-6987-4c94-a2e8-045e2c92dd04',
      events: [{name: 'search', attrs}],
    }),
    keepalive: true,
    credentials: 'omit',
    referrerPolicy: 'no-referrer',
  }).catch(() => undefined);
}
