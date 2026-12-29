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

interface Beacon {
  init: (options: {site: string; capture: false; context: false}) => void;
  track: (name: string, attrs: Record<string, string | number>) => Promise<boolean>;
}
declare global {
  interface Window {
    beacon?: Beacon;
  }
}

let beaconReady: Promise<Beacon | null> | undefined;
function loadBeacon(): Promise<Beacon | null> {
  if (location.origin !== 'https://www.sixdegreesofwikipedia.com') return Promise.resolve(null);
  return (beaconReady ??= new Promise((resolve) => {
    const script = document.createElement('script');
    script.src = 'https://runbeacon.dev/v1/beacon.js';
    script.referrerPolicy = 'no-referrer';
    script.onload = () => {
      const beacon = window.beacon;
      beacon?.init({site: 'da9db9ca-6987-4c94-a2e8-045e2c92dd04', capture: false, context: false});
      resolve(beacon ?? null);
    };
    script.onerror = () => resolve(null);
    document.head.appendChild(script);
  }));
}

export function reportSearch(attempt: SearchAttempt): void {
  // The browser collector accepts scalar values only; missing data is omitted.
  const attrs: Record<string, string | number> = {
    outcome: attempt.outcome,
    durationMs: Math.round(attempt.durationMs),
  };
  if (attempt.datasetDate !== null) attrs.datasetDate = attempt.datasetDate;
  if (attempt.degrees !== null) attrs.degrees = attempt.degrees;
  if (attempt.pathsReturned !== null) attrs.pathsReturned = attempt.pathsReturned;
  if (attempt.outcome === 'error') attrs.failureReason = attempt.failureReason;
  void loadBeacon()
    .then((beacon) => beacon?.track('search', attrs))
    .catch(() => undefined);
}
