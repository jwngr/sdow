import {autocompleteLite, useCombobox} from '@szhsin/react-autocomplete';
import React, {useCallback, useEffect, useLayoutEffect, useRef, useState} from 'react';

import {SDOW_USER_AGENT, WIKIPEDIA_API_URL} from '../resources/constants';
import {WikipediaPage} from '../types';
import {getRandomPageTitle} from '../utils';
import styles from './PageInput.module.css';
import {PageInputSuggestion} from './PageInputSuggestion';

interface SearchResult {
  ns?: number;
  title?: string;
  terms?: {description?: string[]};
  thumbnail?: {source?: string};
}

type PageSuggestion = Pick<WikipediaPage, 'title' | 'thumbnailUrl'> & {
  readonly description: string;
};

export const PageInput: React.FC<{
  readonly title: string;
  readonly setTitle: (title: string) => void;
  readonly placeholderText: string;
  readonly setPlaceholderText: (placeholderText: string) => void;
}> = ({title, setTitle, placeholderText, setPlaceholderText}) => {
  const [suggestions, setSuggestions] = useState<PageSuggestion[]>([]);
  const [resultsQuery, setResultsQuery] = useState('');
  const [pending, setPending] = useState(false);
  const [showSearching, setShowSearching] = useState(false);
  const [showSpinner, setShowSpinner] = useState(false);
  const [message, setMessage] = useState('');
  const suggestionTimer = useRef<number | undefined>(undefined);
  const searchingTimer = useRef<number | undefined>(undefined);
  const spinnerTimer = useRef<number | undefined>(undefined);
  const requestController = useRef<AbortController | null>(null);
  const renderedTitle = useRef(title);
  const titleChangedByInput = useRef<string | null>(null);

  // Update placeholder text every 5 seconds when the title is empty.
  useEffect(() => {
    if (title !== '') return;

    const intervalId = setInterval(() => {
      setPlaceholderText(getRandomPageTitle());
    }, 5_000);

    return () => clearInterval(intervalId);
  }, [setPlaceholderText, title]);

  const loadSuggestions = useCallback(async (query: string, signal: AbortSignal) => {
    if (signal.aborted) return;
    const url = new URL(WIKIPEDIA_API_URL);
    url.search = new URLSearchParams({
      action: 'query',
      format: 'json',
      gpssearch: query,
      generator: 'prefixsearch',
      prop: 'pageprops|pageimages|pageterms',
      redirects: '',
      ppprop: 'displaytitle',
      piprop: 'thumbnail',
      pithumbsize: '160',
      pilimit: '30',
      wbptterms: 'description',
      gpsnamespace: '0',
      gpslimit: '5',
      origin: '*',
    }).toString();

    try {
      const response = await fetch(url, {
        method: 'GET',
        headers: {'Api-User-Agent': SDOW_USER_AGENT},
        signal,
      });
      if (signal.aborted) return;
      if (!response.ok) throw new Error('Suggestion request failed');

      const data: {query?: {pages?: Record<string, SearchResult>}} = await response.json();
      if (signal.aborted) return;

      const pageResults = data?.query?.pages;
      if (!pageResults || typeof pageResults !== 'object') {
        setSuggestions([]);
        setResultsQuery(query);
        setMessage('No suggestions found');
        return;
      }
      const newSuggestions: PageSuggestion[] = [];
      for (const page of Object.values(pageResults)) {
        if (!page || typeof page !== 'object') continue;
        const {ns, title, terms, thumbnail} = page;
        if (ns === 0 && typeof title === 'string') {
          const description = terms?.description?.[0];
          const thumbnailUrl = thumbnail?.source;
          newSuggestions.push({
            title,
            description:
              typeof description === 'string'
                ? description.charAt(0).toUpperCase() + description.slice(1)
                : '',
            thumbnailUrl: typeof thumbnailUrl === 'string' ? thumbnailUrl : undefined,
          });
        }
      }
      setSuggestions(newSuggestions);
      setResultsQuery(query);
      setMessage(newSuggestions.length ? '' : 'No suggestions found');
    } catch {
      if (!signal.aborted) setMessage('Suggestions unavailable');
    } finally {
      if (!signal.aborted) {
        window.clearTimeout(spinnerTimer.current);
        window.clearTimeout(searchingTimer.current);
        setPending(false);
        setShowSearching(false);
        setShowSpinner(false);
      }
    }
  }, []);

  const cancelSuggestions = useCallback(() => {
    window.clearTimeout(suggestionTimer.current);
    window.clearTimeout(searchingTimer.current);
    window.clearTimeout(spinnerTimer.current);
    setPending(false);
    setShowSearching(false);
    setShowSpinner(false);
    requestController.current?.abort();
    requestController.current = null;
  }, []);
  const clearSuggestions = useCallback(() => {
    cancelSuggestions();
    setSuggestions([]);
    setMessage('');
  }, [cancelSuggestions]);

  useLayoutEffect(() => {
    if (renderedTitle.current !== title) {
      renderedTitle.current = title;
      if (titleChangedByInput.current === title) {
        titleChangedByInput.current = null;
      } else {
        clearSuggestions();
      }
    }
  }, [clearSuggestions, title]);

  useEffect(
    () => () => {
      cancelSuggestions();
    },
    [cancelSuggestions]
  );

  const requestSuggestions = useCallback(
    (value: string) => {
      cancelSuggestions();
      const query = value.trim();
      if (!query) {
        setSuggestions([]);
        setMessage('');
        return;
      }
      setMessage('');
      setPending(true);
      const controller = new AbortController();
      requestController.current = controller;
      spinnerTimer.current = window.setTimeout(() => setShowSpinner(true), 500);
      suggestionTimer.current = window.setTimeout(() => {
        searchingTimer.current = window.setTimeout(() => setShowSearching(true), 100);
        void loadSuggestions(query, controller.signal);
      }, 200);
    },
    [cancelSuggestions, loadSuggestions]
  );

  const normalizedTitle = title.trim().toLocaleLowerCase();
  const visibleSuggestions =
    normalizedTitle === resultsQuery.toLocaleLowerCase()
      ? suggestions
      : normalizedTitle
        ? suggestions.filter((suggestion) =>
            suggestion.title.toLocaleLowerCase().startsWith(normalizedTitle)
          )
        : [];

  const {getInputProps, getListProps, getItemProps, open, focusIndex} = useCombobox({
    items: visibleSuggestions,
    value: title,
    onChange: (value) => {
      titleChangedByInput.current = value ?? '';
      setTitle(value ?? '');
    },
    onSelectChange: (item) => {
      if (item) clearSuggestions();
    },
    getItemValue: (item) => item.title,
    feature: autocompleteLite({rovingText: true}),
  });
  const inputProps = getInputProps();

  return (
    <div className={styles.autosuggestWrapper}>
      <input
        {...inputProps}
        className="react-autosuggest__input"
        placeholder={placeholderText}
        onInput={(event) => {
          inputProps.onChange?.(event as unknown as React.ChangeEvent<HTMLInputElement>);
          requestSuggestions(event.currentTarget.value);
        }}
        onFocus={() => requestSuggestions(title)}
        onBlur={(event) => {
          inputProps.onBlur?.(event);
          cancelSuggestions();
        }}
      />
      <div
        className={`react-autosuggest__suggestions-container${open && normalizedTitle && (pending || message || visibleSuggestions.length) ? ' react-autosuggest__suggestions-container--open' : ''}`}
      >
        <ul
          {...(getListProps() as unknown as React.HTMLAttributes<HTMLUListElement>)}
          className="react-autosuggest__suggestions-list"
          onMouseDown={(event) => event.preventDefault()}
        >
          {visibleSuggestions.map((suggestion, index) => (
            <li
              {...(getItemProps({
                item: suggestion,
                index,
              }) as unknown as React.HTMLAttributes<HTMLLIElement>)}
              key={suggestion.title}
              className={`react-autosuggest__suggestion${focusIndex === index ? ' react-autosuggest__suggestion--highlighted' : ''}`}
            >
              <PageInputSuggestion {...suggestion} />
            </li>
          ))}
        </ul>
        {(showSpinner || (pending && !visibleSuggestions.length) || (!pending && message)) && (
          <div className={styles.suggestionStatus} role="status" aria-live="polite">
            {showSpinner && <span className={styles.spinner} aria-hidden="true" />}
            {pending ? (showSearching ? 'Searching Wikipedia…' : null) : message}
          </div>
        )}
      </div>
    </div>
  );
};
