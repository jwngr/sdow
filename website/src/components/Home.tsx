import React, {FormEvent, useEffect, useLayoutEffect, useRef, useState} from 'react';

import {fetchShortestPaths} from '../api';
import {submitSearch, type AppLocation} from '../navigation';
import {reportSearch, SearchError, type SearchFailureReason} from '../searchAnalytics';
import {getRandomPageTitle} from '../utils';
import {Button} from './common/Button';
import {Logo} from './common/Logo';
import styles from './Home.module.css';
import {Loading} from './Loading';
import {NavLinks} from './NavLinks';
import {PageInput} from './PageInput';
import {SwapInputValuesButton} from './SwapInputValuesButton';

async function loadSearch({source, target}: AppLocation, signal: AbortSignal) {
  const start = Date.now();
  const [{response, durationInSeconds}, {Results}] = await Promise.all([
    fetchShortestPaths({sourcePageTitle: source, targetPageTitle: target, signal}).then(
      (response) => ({response, durationInSeconds: ((Date.now() - start) / 1000).toFixed(2)})
    ),
    import('./Results').catch(() => {
      throw new SearchError(
        'results_load_error',
        'Could not load the results. Please reload the page and try again.'
      );
    }),
  ]);
  return {Results, response, durationInSeconds};
}

function searchError(error: unknown) {
  if (error instanceof TypeError) {
    return 'Whoops... Six Degrees of Wikipedia is temporarily unavailable. Please try again in a few seconds.';
  }
  if (error instanceof Error && error.message) return error.message;
  return 'Whoops... something is broken and has been reported. In the mean time, please try a different search.';
}

const ErrorMessage: React.FC<{readonly text: string}> = ({text}) => {
  const tokens = text.split('"');

  return (
    <p className={styles.errorMessage}>
      {tokens.map((token, i) =>
        // Bold page titles in the provided error message.
        i % 2 === 0 ? <span key={i}>{token}</span> : <b key={i}>"{token}"</b>
      )}
    </p>
  );
};

export const Home: React.FC<{location: AppLocation}> = ({location}) => {
  const aboutDialog = useRef<HTMLDialogElement>(null);

  const [sourcePageTitle, setSourcePageTitle] = useState(location.source);
  const [targetPageTitle, setTargetPageTitle] = useState(location.target);

  const [sourcePagePlaceholderText, setSourcePagePlaceholderText] = useState(getRandomPageTitle);
  const [targetPagePlaceholderText, setTargetPagePlaceholderText] = useState(getRandomPageTitle);

  const [result, setResult] = useState<Awaited<ReturnType<typeof loadSearch>> | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const pendingReport = useRef<{
    result?: Awaited<ReturnType<typeof loadSearch>>;
    error?: string;
    started: number;
    reason?: SearchFailureReason;
  } | null>(null);
  const isFetchingResults = location.submitted && !result && !errorMessage;

  useLayoutEffect(() => {
    // Restore the form when the browser moves to a different history entry.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setSourcePageTitle(location.source);
    setTargetPageTitle(location.target);
    setResult(null);
    setErrorMessage(null);
    pendingReport.current = null;
    if (!location.submitted) return;

    const controller = new AbortController();
    const {signal} = controller;
    const started = performance.now();
    void loadSearch(location, signal).then(
      (result) => {
        if (!signal.aborted) {
          pendingReport.current = {result, started};
          setResult(result);
        }
      },
      (error: unknown) => {
        if (!signal.aborted) {
          const message = searchError(error);
          pendingReport.current = {
            error: message,
            started,
            reason: error instanceof SearchError ? error.reason : 'unknown',
          };
          setErrorMessage(message);
        }
      }
    );
    return () => controller.abort();
  }, [location]);

  useEffect(() => {
    const pending = pendingReport.current;
    if (!pending || (pending.result !== result && pending.error !== errorMessage)) return;
    pendingReport.current = null;
    const durationMs = performance.now() - pending.started;
    if (pending.result) {
      const {paths, datasetDate} = pending.result.response;
      reportSearch(
        paths.length
          ? {
              outcome: 'results_shown',
              durationMs,
              datasetDate,
              degrees: paths[0].length - 1,
              pathsReturned: paths.length,
            }
          : {outcome: 'no_path', durationMs, datasetDate, degrees: null, pathsReturned: 0}
      );
    } else {
      reportSearch({
        outcome: 'error',
        durationMs,
        datasetDate: null,
        degrees: null,
        pathsReturned: null,
        failureReason: pending.reason ?? 'unknown',
      });
    }
  }, [result, errorMessage]);

  return (
    <div>
      <Logo replace />

      <NavLinks handleOpenModal={() => aboutDialog.current?.showModal()} />

      <dialog
        className={styles.aboutDialog}
        ref={aboutDialog}
        aria-label="About Six Degrees of Wikipedia"
        closedby="any"
      >
        <button type="button" aria-label="Close" onClick={() => aboutDialog.current?.close()}>
          ×
        </button>
        <p>
          <b>Six Degrees of Wikipedia</b> finds the shortest paths between Wikipedia pages by
          following links from one page to another. It is inspired by the concept of{' '}
          <a href="https://en.wikipedia.org/wiki/Six_degrees_of_separation">
            six degrees of separation
          </a>
          .
        </p>
        <p>Enter two page titles and click “Go!” to see how they’re connected.</p>
        <p>
          Wikipedia is a registered trademark of the Wikimedia Foundation. This site is an
          independent project and is not affiliated.
        </p>
        <p>
          A project by{' '}
          <a href="https://jwn.gr/">
            <b>Jacob Wenger</b>
          </a>
        </p>
        <p>
          Wikipedia data as of <b>December 1, 2026</b>
        </p>
      </dialog>

      <p className={styles.prompt}>Find the shortest paths from</p>
      <form
        onSubmit={(event: FormEvent<HTMLFormElement>) => {
          event.preventDefault();
          submitSearch(
            sourcePageTitle.trim() || sourcePagePlaceholderText,
            targetPageTitle.trim() || targetPagePlaceholderText
          );
        }}
      >
        <div className={styles.inputFlexContainer}>
          <PageInput
            title={sourcePageTitle}
            setTitle={setSourcePageTitle}
            placeholderText={sourcePagePlaceholderText}
            setPlaceholderText={setSourcePagePlaceholderText}
          />
          <SwapInputValuesButton
            canSwap={targetPageTitle.trim().length > 0 && sourcePageTitle.trim().length > 0}
            onClick={() => {
              setSourcePageTitle(targetPageTitle);
              setTargetPageTitle(sourcePageTitle);
            }}
          />
          <PageInput
            title={targetPageTitle}
            setTitle={setTargetPageTitle}
            placeholderText={targetPagePlaceholderText}
            setPlaceholderText={setTargetPagePlaceholderText}
          />
        </div>

        {isFetchingResults ? null : (
          <Button className={styles.searchButton} type="submit">
            Go!
          </Button>
        )}
      </form>

      {errorMessage !== null ? (
        <ErrorMessage text={errorMessage} />
      ) : isFetchingResults ? (
        <Loading />
      ) : result ? (
        <result.Results {...result.response} durationInSeconds={result.durationInSeconds} />
      ) : null}
    </div>
  );
};
