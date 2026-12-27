import {SDOW_API_URL} from './resources/constants';
import {
  ShortestPathsApiResponse,
  ShortestPathsErrorResponse,
  WikipediaPage,
  WikipediaPageDetails,
  WikipediaPageId,
} from './types';

interface FetchShortestPathsResponse {
  readonly paths: readonly WikipediaPageId[][];
  readonly pagesById: Record<WikipediaPageId, WikipediaPage>;
  readonly sourcePageTitle: string;
  readonly targetPageTitle: string;
  readonly isSourceRedirected: boolean;
  readonly isTargetRedirected: boolean;
}

export async function fetchShortestPaths({
  sourcePageTitle,
  targetPageTitle,
}: {
  readonly sourcePageTitle: string;
  readonly targetPageTitle: string;
}): Promise<FetchShortestPathsResponse> {
  const response = await fetch(`${SDOW_API_URL}/paths`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({source: sourcePageTitle, target: targetPageTitle}),
  });

  if (!response.ok) {
    const data = (await response.json()) as ShortestPathsErrorResponse;
    throw new Error(`Failed to find shortest path: ${data.error}`);
  }

  const data = (await response.json()) as ShortestPathsApiResponse;

  return {
    paths: data.paths.map((path) => path.map((pageId) => pageId.toString())),
    pagesById: data.pages,
    sourcePageTitle: data.sourcePageTitle,
    targetPageTitle: data.targetPageTitle,
    isSourceRedirected: data.isSourceRedirected,
    isTargetRedirected: data.isTargetRedirected,
  };
}

export async function fetchPageDetails(ids: readonly WikipediaPageId[], signal: AbortSignal) {
  const request = () =>
    fetch(`${SDOW_API_URL}/details`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ids: ids.map(Number)}),
      signal,
    });

  let response = await request();
  if (response.status === 503) {
    const error = (await response.json()) as {retryAfterMs?: unknown} | null;
    const retryAfterMs = error?.retryAfterMs;
    // Retry one short cooldown announced by the backend. Longer upstream pauses
    // and ordinary errors can use the list's retry button.
    if (
      typeof retryAfterMs === 'number' &&
      Number.isInteger(retryAfterMs) &&
      retryAfterMs > 0 &&
      retryAfterMs <= 5000
    ) {
      await new Promise((resolve) => setTimeout(resolve, retryAfterMs));
      signal.throwIfAborted();
      response = await request();
    }
  }

  if (!response.ok) throw new Error('Page details are unavailable.');
  const data: {pages: Record<WikipediaPageId, WikipediaPageDetails>} = await response.json();
  return data.pages;
}
