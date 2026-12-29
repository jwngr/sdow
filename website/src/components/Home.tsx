import React, {FormEvent, useCallback, useEffect, useRef, useState} from 'react';
import {useLocation, useNavigate} from 'react-router-dom';

import {fetchShortestPaths} from '../api';
import {getRandomPageTitle} from '../utils';
import {Button} from './common/Button';
import {Logo} from './common/Logo';
import styles from './Home.module.css';
import {Loading} from './Loading';
import {NavLinks} from './NavLinks';
import {PageInput} from './PageInput';
import {SwapInputValuesButton} from './SwapInputValuesButton';

interface ShortestPathsState {
  readonly Results: typeof import('./Results').Results;
  readonly response: Awaited<ReturnType<typeof fetchShortestPaths>>;
  readonly durationInSeconds: string;
}

// Share the module request across searches without loading it before the first search.
let resultsModule: Promise<typeof import('./Results')> | undefined;
const loadResults = () => (resultsModule ??= import('./Results'));

class ResultsLoadError extends Error {}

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

export const Home: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();

  const aboutDialog = useRef<HTMLDialogElement>(null);

  const searchParamsFromUrl = new URLSearchParams(location.search);
  const [sourcePageTitle, setSourcePageTitle] = useState(searchParamsFromUrl.get('source') || '');
  const [targetPageTitle, setTargetPageTitle] = useState(searchParamsFromUrl.get('target') || '');

  const [sourcePagePlaceholderText, setSourcePagePlaceholderText] = useState(getRandomPageTitle());
  const [targetPagePlaceholderText, setTargetPagePlaceholderText] = useState(getRandomPageTitle());

  const [shortestPathsState, setShortestPathsState] = useState<ShortestPathsState | null>(null);
  const [isFetchingResults, setIsFetchingResults] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const requestIdRef = useRef(0);
  const abortControllerRef = useRef<AbortController | null>(null);

  const runSearch = useCallback(async (source: string, target: string, requestId: number) => {
    abortControllerRef.current?.abort();
    const controller = new AbortController();
    abortControllerRef.current = controller;
    const startTimeInMilliseconds = Date.now();

    setShortestPathsState(null);
    setIsFetchingResults(true);
    setErrorMessage(null);

    try {
      const [{response, durationInSeconds}, {Results}] = await Promise.all([
        fetchShortestPaths({
          sourcePageTitle: source,
          targetPageTitle: target,
          signal: controller.signal,
        }).then((response) => ({
          response,
          durationInSeconds: ((Date.now() - startTimeInMilliseconds) / 1000).toFixed(2),
        })),
        loadResults().catch(() => {
          throw new ResultsLoadError();
        }),
      ]);

      if (requestId !== requestIdRef.current || controller.signal.aborted) return;
      setShortestPathsState({Results, response, durationInSeconds});
    } catch (error: unknown) {
      if (requestId !== requestIdRef.current || controller.signal.aborted) return;
      const errorText = error instanceof Error ? error.message : '';
      if (error instanceof ResultsLoadError) {
        setErrorMessage('Could not load the results. Please reload the page and try again.');
      } else if (error instanceof TypeError) {
        setErrorMessage(
          'Whoops... Six Degrees of Wikipedia is temporarily unavailable. Please try again in a few seconds.'
        );
      } else {
        const defaultErrorMessage =
          'Whoops... something is broken and has been reported. In the mean time, please try a different search.';

        setErrorMessage(errorText || defaultErrorMessage);
      }
    } finally {
      if (requestId === requestIdRef.current) setIsFetchingResults(false);
    }
  }, []);

  const submitSearch = useCallback(
    (sourceValue: string, targetValue: string) => {
      const source = sourceValue.trim() || sourcePagePlaceholderText;
      const target = targetValue.trim() || targetPagePlaceholderText;
      requestIdRef.current += 1;
      abortControllerRef.current?.abort();
      const searchParams = new URLSearchParams({source, target});
      navigate({search: searchParams.toString()}, {state: {sdowSearch: true}});
    },
    [navigate, sourcePagePlaceholderText, targetPagePlaceholderText]
  );

  useEffect(() => {
    const params = new URLSearchParams(location.search);
    const source = params.get('source') ?? '';
    const target = params.get('target') ?? '';
    // URL history navigation is the external event that restores these controlled input values.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setSourcePageTitle(source);
    setTargetPageTitle(target);
    if ((location.state as {sdowSearch?: unknown} | null)?.sdowSearch === true) {
      const requestId = ++requestIdRef.current;
      void runSearch(source, target, requestId);
      return;
    }

    requestIdRef.current += 1;
    abortControllerRef.current?.abort();
    abortControllerRef.current = null;
    setShortestPathsState(null);
    setIsFetchingResults(false);
    setErrorMessage(null);
  }, [location.key, location.search, location.state, runSearch]);

  useEffect(
    () => () => {
      requestIdRef.current += 1;
      abortControllerRef.current?.abort();
    },
    []
  );

  return (
    <div>
      <Logo
        onClick={(event) => {
          if (
            event.button !== 0 ||
            event.metaKey ||
            event.ctrlKey ||
            event.altKey ||
            event.shiftKey
          ) {
            return;
          }
          event.preventDefault();
          requestIdRef.current += 1;
          abortControllerRef.current?.abort();
          abortControllerRef.current = null;
          setSourcePageTitle('');
          setTargetPageTitle('');

          setShortestPathsState(null);
          setIsFetchingResults(false);
          setErrorMessage(null);
          navigate({search: ''}, {replace: true, state: null});
        }}
      />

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
          submitSearch(sourcePageTitle, targetPageTitle);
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
      ) : shortestPathsState ? (
        <shortestPathsState.Results
          {...shortestPathsState.response}
          durationInSeconds={shortestPathsState.durationInSeconds}
        />
      ) : null}
    </div>
  );
};
