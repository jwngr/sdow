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
  signal,
}: {
  readonly sourcePageTitle: string;
  readonly targetPageTitle: string;
  readonly signal?: AbortSignal;
}): Promise<FetchShortestPathsResponse> {
  const response = await fetch(`${SDOW_API_URL}/paths`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({source: sourcePageTitle, target: targetPageTitle}),
    signal,
  });

  let data: unknown;
  try {
    data = await response.json();
  } catch {
    if (!response.ok) {
      throw new Error(
        'Whoops... Six Degrees of Wikipedia is temporarily unavailable. Please try again in a few seconds.'
      );
    }
    throw new Error(
      'Whoops... something is broken and has been reported. In the mean time, please try a different search.'
    );
  }

  if (!response.ok) {
    const error = data as Partial<ShortestPathsErrorResponse> | null;
    throw new Error(
      typeof error?.error === 'string'
        ? `Failed to find shortest path: ${error.error}`
        : 'Whoops... Six Degrees of Wikipedia is temporarily unavailable. Please try again in a few seconds.'
    );
  }

  const pathsData = data as ShortestPathsApiResponse;

  return {
    paths: pathsData.paths.map((path) => path.map((pageId) => pageId.toString())),
    pagesById: pathsData.pages,
    sourcePageTitle: pathsData.sourcePageTitle,
    targetPageTitle: pathsData.targetPageTitle,
    isSourceRedirected: pathsData.isSourceRedirected,
    isTargetRedirected: pathsData.isTargetRedirected,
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
