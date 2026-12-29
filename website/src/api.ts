import {SDOW_API_URL} from './resources/constants';
import {SearchError, type SearchFailureReason} from './searchAnalytics';
import {
  ShortestPathsApiResponse,
  ShortestPathsErrorResponse,
  WikipediaPage,
  WikipediaPageDetails,
  WikipediaPageId,
} from './types';

interface FetchShortestPathsResponse {
  readonly datasetDate: string | null;
  readonly paths: readonly WikipediaPageId[][];
  readonly pagesById: Record<WikipediaPageId, WikipediaPage>;
  readonly sourcePageTitle: string;
  readonly targetPageTitle: string;
  readonly isSourceRedirected: boolean;
  readonly isTargetRedirected: boolean;
}

function responseFailure(status: number): SearchFailureReason {
  if (status === 400 || status === 413) return 'invalid_input';
  if (status === 429) return 'rate_limited';
  if (status === 502 || status === 503) return 'service_unavailable';
  if (status === 504) return 'timeout';
  if (status >= 500) return 'server_error';
  return 'unknown';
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
  let response: Response;
  try {
    response = await fetch(`${SDOW_API_URL}/paths`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({source: sourcePageTitle, target: targetPageTitle}),
      signal,
    });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new SearchError(
      error instanceof TypeError ? 'network_error' : 'unknown',
      'Whoops... Six Degrees of Wikipedia is temporarily unavailable. Please try again in a few seconds.'
    );
  }

  let data: unknown;
  try {
    data = await response.json();
  } catch (error) {
    if (signal?.aborted) throw error;
    if (!response.ok) {
      throw new SearchError(
        responseFailure(response.status),
        'Whoops... Six Degrees of Wikipedia is temporarily unavailable. Please try again in a few seconds.'
      );
    }
    throw new SearchError(
      error instanceof TypeError ? 'network_error' : 'unexpected_response',
      'Whoops... something is broken and has been reported. In the mean time, please try a different search.'
    );
  }

  if (!response.ok) {
    const error = data as Partial<ShortestPathsErrorResponse> | null;
    throw new SearchError(
      response.status === 503 && error?.code === 'timeout'
        ? 'timeout'
        : responseFailure(response.status),
      typeof error?.error === 'string'
        ? `Failed to find shortest path: ${error.error}`
        : 'Whoops... Six Degrees of Wikipedia is temporarily unavailable. Please try again in a few seconds.'
    );
  }

  const pathsData = data as ShortestPathsApiResponse;

  if (
    !pathsData ||
    !Array.isArray(pathsData.paths) ||
    !pathsData.paths.every(
      (path) => Array.isArray(path) && path.length > 0 && path.every((id) => Number.isInteger(id))
    ) ||
    (pathsData.paths.length > 0 &&
      (!pathsData.pages ||
        typeof pathsData.pages !== 'object' ||
        Array.isArray(pathsData.pages))) ||
    typeof pathsData.sourcePageTitle !== 'string' ||
    typeof pathsData.targetPageTitle !== 'string' ||
    typeof pathsData.isSourceRedirected !== 'boolean' ||
    typeof pathsData.isTargetRedirected !== 'boolean'
  ) {
    throw new SearchError(
      'unexpected_response',
      'Could not read the search results. Please try again.'
    );
  }

  if (
    pathsData.paths.some((path) =>
      path.some((id: number) => {
        const page = pathsData.pages[String(id)];
        return !page || typeof page.title !== 'string' || typeof page.url !== 'string';
      })
    )
  ) {
    throw new SearchError(
      'unexpected_response',
      'Could not read the search results. Please try again.'
    );
  }

  return {
    datasetDate:
      typeof pathsData.datasetDate === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(pathsData.datasetDate)
        ? pathsData.datasetDate
        : null,
    paths: pathsData.paths.map((path) => path.map((pageId: number) => pageId.toString())),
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
