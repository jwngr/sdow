export type WikipediaPageId = string;

export interface WikipediaPage extends WikipediaPageDetails {
  readonly title: string;
  readonly url: string;
}

export interface WikipediaPageDetails {
  readonly description?: string;
  readonly thumbnailUrl?: string;
}

export interface ShortestPathsApiResponse {
  readonly datasetDate?: string | null;
  readonly paths: readonly number[][];
  readonly pages: Record<string, WikipediaPage>;
  readonly sourcePageTitle: string;
  readonly targetPageTitle: string;
  readonly isSourceRedirected: boolean;
  readonly isTargetRedirected: boolean;
}

export interface ShortestPathsErrorResponse {
  readonly error: string;
  readonly code?: string;
}

export interface BlogPostInfo {
  readonly id: string;
  readonly date: string;
  readonly title: string;
  readonly author: string;
  readonly description: string;
}
