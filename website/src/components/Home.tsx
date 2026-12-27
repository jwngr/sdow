import React, {FormEvent, useCallback, useEffect, useRef, useState} from 'react';
import ReactModal from 'react-modal';
import {useLocation, useNavigate} from 'react-router-dom';
import styled from 'styled-components';

import {fetchShortestPaths} from '../api';
import {WikipediaPage, WikipediaPageId} from '../types';
import {getRandomPageTitle} from '../utils';
import {Button} from './common/Button';
import {Logo} from './common/Logo';
import {Loading} from './Loading';
import {NavLinks} from './NavLinks';
import {PageInput} from './PageInput';
import {SwapInputValuesButton} from './SwapInputValuesButton';

interface ShortestPathsState {
  readonly Results: typeof import('./Results').Results;
  readonly paths: readonly WikipediaPageId[][];
  readonly pagesById: Record<WikipediaPageId, WikipediaPage>;
  readonly sourcePageTitle: string;
  readonly targetPageTitle: string;
  readonly isSourceRedirected: boolean;
  readonly isTargetRedirected: boolean;
  readonly durationInSeconds: string;
}

// Share the module request across searches without loading it before the first search.
let resultsModule: Promise<typeof import('./Results')> | undefined;
const loadResults = () => (resultsModule ??= import('./Results'));

class ResultsLoadError extends Error {}

ReactModal.setAppElement('#root');

const Modal = styled(ReactModal)`
  position: absolute;
  top: 60px;
  right: 20px;
  width: 400px;
  padding: 12px;
  z-index: 10;
  text-align: justify;
  border: solid 3px ${({theme}) => theme.colors.darkGreen};
  background: ${({theme}) => theme.colors.creme};

  p {
    font-size: 16px;
    font-family: 'Quicksand';
    line-height: 1.5;
    margin-bottom: 12px;
  }

  p:last-of-type {
    margin-bottom: 0;
  }

  a,
  a:visited {
    color: ${({theme}) => theme.colors.darkGreen};
    transition: color 0.5s;
  }

  a:hover {
    color: ${({theme}) => theme.colors.red};
  }

  @media (max-width: 600px) {
    width: 80%;
    top: 104px;
    left: 10%;
  }
`;

const P = styled.p`
  margin: 16px;
  font-size: 32px;
  text-align: center;
  color: ${({theme}) => theme.colors.darkGreen};

  @media (max-width: 600px) {
    margin: 12px;
    font-size: 24px;
  }
`;

const InputFlexContainer = styled.div`
  display: flex;
  flex-direction: row;
  align-items: center;
  justify-content: center;
  margin-bottom: 28px;

  @media (max-width: 1200px) {
    flex-direction: column;
  }
`;

const SearchButtonWrapper = styled(Button)`
  width: 240px;
  height: 72px;
  margin: 0 auto 40px;
  font-size: 32px;
  border-radius: 8px;

  @media (max-width: 600px) {
    width: 200px;
    height: 60px;
    font-size: 28px;
  }
`;

const ErrorMessageWrapper = styled.p`
  width: 700px;
  margin: 40px auto;
  font-size: 28px;
  text-align: center;
  line-height: 1.5;
  color: ${({theme}) => theme.colors.red};
  text-shadow: black 1px 1px;

  @media (max-width: 1200px) {
    width: 70%;
    font-size: 24px;
  }
`;

const ErrorMessage: React.FC<{readonly text: string}> = ({text}) => {
  const tokens = text.split('"');

  return (
    <ErrorMessageWrapper>
      {tokens.map((token, i) =>
        // Bold page titles in the provided error message.
        i % 2 === 0 ? <span key={i}>{token}</span> : <b key={i}>"{token}"</b>
      )}
    </ErrorMessageWrapper>
  );
};

export const Home: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();

  const [showModal, setShowModal] = useState(false);

  // Initialize the source and target page titles from the URL.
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
  const handledHistoryTokenRef = useRef<number | null>(null);

  const handleOpenModal = () => setShowModal(true);
  const handleCloseModal = () => setShowModal(false);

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
      setShortestPathsState({
        Results,
        paths: response.paths,
        pagesById: response.pagesById,
        sourcePageTitle: response.sourcePageTitle,
        targetPageTitle: response.targetPageTitle,
        isSourceRedirected: response.isSourceRedirected,
        isTargetRedirected: response.isTargetRedirected,
        durationInSeconds,
      });
    } catch (error: unknown) {
      if (requestId !== requestIdRef.current || controller.signal.aborted) return;
      if (error instanceof ResultsLoadError) {
        setErrorMessage('Could not load the results. Please reload the page and try again.');
      } else if (
        (error as Error).message === 'Network Error' ||
        error instanceof TypeError ||
        (error instanceof Error && error.name === 'TypeError')
      ) {
        // This can happen when the server is down, the Flask app is not running, or when the
        // FLASK_DEBUG environment variable is set to 1 and there is a 5xx server error (see
        // https://github.com/corydolphin/flask-cors/issues/67 for details).
        setErrorMessage(
          'Whoops... Six Degrees of Wikipedia is temporarily unavailable. Please try again in a few seconds.'
        );
      } else {
        // This can happen when there is a 4xx or 5xx error (except for the case noted in the
        // comment above).
        const defaultErrorMessage =
          'Whoops... something is broken and has been reported. In the mean time, please try a different search.';

        setErrorMessage((error as Error).message || defaultErrorMessage);
      }
    } finally {
      if (requestId === requestIdRef.current) setIsFetchingResults(false);
    }
  }, []);

  const submitSearch = useCallback(
    (sourceValue: string, targetValue: string) => {
      const source = sourceValue.trim() || sourcePagePlaceholderText;
      const target = targetValue.trim() || targetPagePlaceholderText;
      setSourcePageTitle(source);
      setTargetPageTitle(target);
      const requestId = ++requestIdRef.current;
      const searchParams = new URLSearchParams({source, target});
      handledHistoryTokenRef.current = requestId;
      navigate({search: searchParams.toString()}, {state: {sdowSearchToken: requestId}});
      void runSearch(source, target, requestId);
    },
    [
      navigate,
      runSearch,
      setSourcePageTitle,
      setTargetPageTitle,
      sourcePagePlaceholderText,
      targetPagePlaceholderText,
    ]
  );

  useEffect(() => {
    const historyToken = (location.state as {sdowSearchToken?: unknown} | null)?.sdowSearchToken;
    if (typeof historyToken !== 'number' || historyToken === handledHistoryTokenRef.current) return;

    handledHistoryTokenRef.current = historyToken;
    const params = new URLSearchParams(location.search);
    const source = params.get('source') ?? '';
    const target = params.get('target') ?? '';
    setSourcePageTitle(source);
    setTargetPageTitle(target);
    const requestId = ++requestIdRef.current;
    void runSearch(source, target, requestId);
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
        onClick={() => {
          requestIdRef.current += 1;
          abortControllerRef.current?.abort();
          abortControllerRef.current = null;
          // Clear page inputs.
          setSourcePageTitle('');
          setTargetPageTitle('');

          // Reset shortest paths reponse data.
          setShortestPathsState(null);
          setIsFetchingResults(false);
          setErrorMessage(null);
          handledHistoryTokenRef.current = null;
          navigate({search: ''}, {replace: true, state: null});
        }}
      />

      <NavLinks handleOpenModal={handleOpenModal} />

      <Modal isOpen={showModal} onRequestClose={handleCloseModal}>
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
      </Modal>

      <P>Find the shortest paths from</P>
      <form
        onSubmit={(event: FormEvent<HTMLFormElement>) => {
          event.preventDefault();
          submitSearch(sourcePageTitle, targetPageTitle);
        }}
      >
        <InputFlexContainer>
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
        </InputFlexContainer>

        {isFetchingResults ? null : <SearchButtonWrapper type="submit">Go!</SearchButtonWrapper>}
      </form>

      {errorMessage !== null ? (
        <ErrorMessage text={errorMessage} />
      ) : isFetchingResults ? (
        <Loading />
      ) : shortestPathsState ? (
        <shortestPathsState.Results
          paths={shortestPathsState.paths}
          pagesById={shortestPathsState.pagesById}
          sourcePageTitle={shortestPathsState.sourcePageTitle}
          targetPageTitle={shortestPathsState.targetPageTitle}
          isSourceRedirected={shortestPathsState.isSourceRedirected}
          isTargetRedirected={shortestPathsState.isTargetRedirected}
          durationInSeconds={shortestPathsState.durationInSeconds}
        />
      ) : null}
    </div>
  );
};
