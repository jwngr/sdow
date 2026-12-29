import React, {useCallback, useEffect, useRef, useState} from 'react';
import Autosuggest from 'react-autosuggest';
import styled from 'styled-components';

import {SDOW_USER_AGENT, WIKIPEDIA_API_URL} from '../resources/constants';
import {WikipediaPage} from '../types';
import {getRandomPageTitle} from '../utils';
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

const AutosuggestWrapper = styled.div`
  width: 500px;
  position: relative;

  .react-autosuggest__input {
    width: 100%;
    height: 72px;
    border: solid 3px ${({theme}) => theme.colors.darkGreen};
    text-align: center;
    font-size: 32px;
    background-color: ${({theme}) => theme.colors.creme};
    padding: 12px;
    text-overflow: ellipsis;

    &::placeholder {
      color: ${({theme}) => theme.colors.darkGreen};
      opacity: 0.5;
      transition: opacity 0.35s ease-in-out;
    }

    &:hover::placeholder {
      opacity: 0.75;
    }

    &:focus::placeholder {
      opacity: 0;
    }
  }

  .react-autosuggest__suggestion {
    padding: 10px;
    cursor: pointer;
    overflow: hidden;
    border-bottom: solid 1px ${({theme}) => theme.colors.gray};

    &:last-of-type {
      border-bottom: none;

      &.react-autosuggest__suggestion--highlighted {
        border-bottom-left-radius: 12px;
        border-bottom-right-radius: 12px;
      }
    }
  }

  .react-autosuggest__suggestion--highlighted {
    background-color: ${({theme}) => theme.colors.gray};
  }

  .react-autosuggest__suggestions-container {
    display: none;
  }

  .react-autosuggest__suggestions-container--open {
    display: block;
    position: absolute;
    top: 69px;
    width: 100%;
    border: solid 3px ${({theme}) => theme.colors.darkGreen};
    background-color: ${({theme}) => theme.colors.creme};
    border-bottom-left-radius: 12px;
    border-bottom-right-radius: 12px;
    z-index: 2;
  }

  .react-autosuggest__suggestions-list {
    margin: 0;
    padding: 0;
    list-style-type: none;
  }

  @media (max-width: 600px) {
    width: 80%;

    .react-autosuggest__input {
      font-size: 24px;
      height: 60px;
    }

    .react-autosuggest__suggestions-container--open {
      top: 57px;
    }
  }
`;

export const PageInput: React.FC<{
  readonly title: string;
  readonly setTitle: (title: string) => void;
  readonly placeholderText: string;
  readonly setPlaceholderText: (placeholderText: string) => void;
}> = ({title, setTitle, placeholderText, setPlaceholderText}) => {
  const [suggestions, setSuggestions] = useState<readonly PageSuggestion[]>([]);
  const suggestionTimer = useRef<number | undefined>(undefined);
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
      if (!response.ok || signal.aborted) return;

      const data: {query?: {pages?: Record<string, SearchResult>}} = await response.json();
      if (signal.aborted) return;

      const pageResults = data?.query?.pages;
      if (!pageResults || typeof pageResults !== 'object') {
        setSuggestions([]);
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
    } catch {
      // Network errors and invalid JSON should leave the input usable and quiet.
    }
  }, []);

  const cancelSuggestions = useCallback(() => {
    window.clearTimeout(suggestionTimer.current);
    requestController.current?.abort();
    requestController.current = null;
  }, []);
  const clearSuggestions = useCallback(() => {
    cancelSuggestions();
    setSuggestions([]);
  }, [cancelSuggestions]);

  useEffect(() => {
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

  const handleInputChange = useCallback(
    (_: React.FormEvent<HTMLElement>, {newValue}: {newValue: string}) => {
      titleChangedByInput.current = newValue;
      setTitle(newValue);
    },
    [setTitle]
  );

  const handleSuggestionsFetchRequested = useCallback(
    ({value, reason}: {value: string; reason: string}) => {
      if (value.trim() === '') {
        clearSuggestions();
        return;
      }
      if (reason === 'input-changed') clearSuggestions();
      else cancelSuggestions();
      const controller = new AbortController();
      requestController.current = controller;
      suggestionTimer.current = window.setTimeout(
        () => loadSuggestions(value, controller.signal),
        300
      );
    },
    [cancelSuggestions, clearSuggestions, loadSuggestions]
  );

  return (
    <AutosuggestWrapper>
      <Autosuggest
        suggestions={suggestions}
        onSuggestionsFetchRequested={handleSuggestionsFetchRequested}
        onSuggestionsClearRequested={clearSuggestions}
        getSuggestionValue={(suggestion) => suggestion.title}
        renderSuggestion={(suggestion) => (
          <PageInputSuggestion
            title={suggestion.title}
            description={suggestion.description}
            thumbnailUrl={suggestion.thumbnailUrl}
          />
        )}
        inputProps={{
          placeholder: placeholderText,
          onChange: handleInputChange,
          onBlur: clearSuggestions,
          value: title,
        }}
      />
    </AutosuggestWrapper>
  );
};
