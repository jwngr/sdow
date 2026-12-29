import {useEffect, useLayoutEffect, useState} from 'react';

function readLocation() {
  const {pathname, search} = window.location;
  const params = new URLSearchParams(search);
  return {
    pathname,
    source: params.get('source') ?? '',
    target: params.get('target') ?? '',
    submitted: history.state === 'search',
  };
}

export type AppLocation = ReturnType<typeof readLocation>;

export function useLocation() {
  const [location, setLocation] = useState(readLocation);
  useLayoutEffect(() => {
    const update = () => setLocation(readLocation());
    window.addEventListener('popstate', update);
    window.addEventListener('sdow:navigate', update);
    return () => {
      window.removeEventListener('popstate', update);
      window.removeEventListener('sdow:navigate', update);
    };
  }, []);
  return location;
}

type Page = '/' | '/blog';

function navigate(
  url: string,
  {replace, state = null}: {replace?: boolean; state?: 'search' | null}
) {
  if (replace) history.replaceState(state, '', url);
  else history.pushState(state, '', url);
  // Only history traversal fires popstate. Notify the app even for a repeat search.
  window.dispatchEvent(new Event('sdow:navigate'));
}

export function submitSearch(source: string, target: string) {
  navigate('/?' + new URLSearchParams({source, target}), {state: 'search'});
}

export function Redirect({to}: {to: Page}) {
  useEffect(() => navigate(to, {replace: true}), [to]);
  return null;
}

export function Link({
  to,
  replace = false,
  className,
  children,
}: {
  to: Page;
  replace?: boolean;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <a
      href={to}
      className={className}
      onClick={(event) => {
        if (
          event.defaultPrevented ||
          event.button !== 0 ||
          event.metaKey ||
          event.ctrlKey ||
          event.altKey ||
          event.shiftKey
        ) {
          return;
        }
        event.preventDefault();
        navigate(to, {replace});
      }}
    >
      {children}
    </a>
  );
}
