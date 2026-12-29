import * as d3 from 'd3';
import React, {useEffect, useMemo, useRef, useState} from 'react';

import {fetchPageDetails} from '../api';
import defaultPageThumbnail from '../images/defaultPageThumbnail.webp';
import {WikipediaPage, WikipediaPageDetails, WikipediaPageId} from '../types';
import {LazyLoadWrapper} from './common/LazyLoadWrapper';
import styles from './ResultsList.module.css';

/** Number of results to load at a time. */
const RESULT_BATCH_LOAD_SIZE = 50;
const MAX_DETAIL_BATCHES = 40;

const ResultListItem: React.FC<{
  readonly path: readonly WikipediaPageId[];
  readonly pagesById: Record<WikipediaPageId, WikipediaPage>;
  readonly details: Record<WikipediaPageId, WikipediaPageDetails>;
}> = ({path, pagesById, details}) => {
  const color = d3.scaleOrdinal(d3.schemeCategory10);

  const pagesContent = path.map((pageId, i) => {
    const page = pagesById[pageId];
    if (!page) return null;
    const {title, url} = page;
    const {description, thumbnailUrl} = details[pageId] ?? {};

    const descriptionContent = description ? (
      <p className={styles.pageDescription}>{description}</p>
    ) : null;

    const highlightColor = d3.rgb(color(i.toString()));
    highlightColor.opacity = 0.9;

    return (
      <a
        className={styles.pageWrapper}
        key={i}
        href={url}
        style={{borderLeftColor: highlightColor.toString()}}
        target="_blank"
      >
        <img
          className={styles.pageImage}
          alt=""
          loading="lazy"
          src={thumbnailUrl || defaultPageThumbnail}
          onError={(event) => {
            if (thumbnailUrl && event.currentTarget.getAttribute('src') === thumbnailUrl) {
              event.currentTarget.src = defaultPageThumbnail;
            }
          }}
        />
        <div className={styles.pageInnerWrapper}>
          <p className={styles.pageTitle}>{title}</p>
          {descriptionContent}
        </div>
      </a>
    );
  });

  return <div className={styles.resultsListItemWrapper}>{pagesContent}</div>;
};

const ResultCards: React.FC<{
  readonly paths: readonly WikipediaPageId[][];
  readonly pagesById: Record<WikipediaPageId, WikipediaPage>;
}> = ({paths, pagesById}) => {
  const [details, setDetails] = useState<Record<WikipediaPageId, WikipediaPageDetails>>({});
  const [failed, setFailed] = useState(false);
  const activeRequest = useRef<AbortController | null>(null);
  const completedBatches = useRef(0);

  useEffect(() => () => activeRequest.current?.abort(), []);

  useEffect(() => {
    if (failed || (activeRequest.current && !activeRequest.current.signal.aborted)) return;
    if (completedBatches.current >= MAX_DETAIL_BATCHES) return;
    const ids = Array.from(new Set(paths.flat()))
      .filter((id) => !Object.prototype.hasOwnProperty.call(details, id))
      .slice(0, 50);
    if (!ids.length) return;

    const controller = new AbortController();
    activeRequest.current = controller;
    void fetchPageDetails(ids, controller.signal)
      .then((pages) => {
        if (controller.signal.aborted) return;
        activeRequest.current = null;
        completedBatches.current += 1;
        // Remember absent fields too so a deleted page gets queried just once.
        setDetails((previous) => ({
          ...previous,
          ...Object.fromEntries(ids.map((id) => [id, pages[id] ?? {}])),
        }));
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        activeRequest.current = null;
        setFailed(true);
      });
  }, [paths, details, failed]);

  return (
    <>
      {failed && (
        <>
          <p className={styles.resultsListSubHeader} role="status">
            Some page details are unavailable.
          </p>
          <button className={styles.loadMoreButton} onClick={() => setFailed(false)}>
            Retry page details
          </button>
        </>
      )}
      <div className={styles.resultsListWrapper}>
        {paths.map((path, i) => (
          <ResultListItem key={i} path={path} pagesById={pagesById} details={details} />
        ))}
      </div>
    </>
  );
};

export const ResultsList: React.FC<{
  readonly paths: readonly WikipediaPageId[][];
  readonly pagesById: Record<WikipediaPageId, WikipediaPage>;
}> = ({paths, pagesById}) => {
  const [maxResultsToDisplay, setMaxResultsToDisplay] = useState(RESULT_BATCH_LOAD_SIZE);
  const numHiddenPaths = paths.length - maxResultsToDisplay;
  const hasMorePaths = numHiddenPaths > 0;

  const handleLoadMore = () => {
    setMaxResultsToDisplay((prev) => prev + RESULT_BATCH_LOAD_SIZE);
  };

  const resultsListItems = useMemo(
    () => paths.slice(0, maxResultsToDisplay),
    [paths, maxResultsToDisplay]
  );

  return (
    <>
      <p className={styles.resultsListHeader}>Individual paths</p>
      <p className={styles.resultsListSubHeader}>
        Showing {Math.min(paths.length, maxResultsToDisplay)} of {paths.length} result
        {paths.length !== 1 ? 's' : ''}
      </p>
      <LazyLoadWrapper fallback={null}>
        <ResultCards paths={resultsListItems} pagesById={pagesById} />
      </LazyLoadWrapper>
      {hasMorePaths && (
        <button className={styles.loadMoreButton} onClick={handleLoadMore}>
          Load {Math.min(numHiddenPaths, RESULT_BATCH_LOAD_SIZE)} more results
        </button>
      )}
    </>
  );
};
