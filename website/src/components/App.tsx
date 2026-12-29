import React, {lazy, Suspense, useEffect, useRef} from 'react';

import {GOOGLE_ANALYTICS_MEASUREMENT_ID} from '../analytics';
import {Redirect, useLocation} from '../navigation';
import {SEARCH_RESULTS_ANALYSIS_POST_ID} from '../resources/constants';
import {Logo} from './common/Logo';
import {Home} from './Home';

const AsyncBlog = lazy(() => import('./blog/Blog').then((module) => ({default: module.Blog})));
const AsyncBlogPost = lazy(() =>
  import('./blog/posts/searchResultsAnalysis/SearchResultsAnalysisPost').then((module) => ({
    default: module.SearchResultsAnalysisPost,
  }))
);

declare global {
  interface Window {
    gtag?: (...args: unknown[]) => void;
  }
}

function usePageViews(pathname: string) {
  const previousPathname = useRef(pathname);

  useEffect(() => {
    if (previousPathname.current === pathname) return;

    const pageLocation = window.location.origin + pathname;
    const pageReferrer = window.location.origin + previousPathname.current;
    previousPathname.current = pathname;

    // Update the tag's current page for subsequent events without sending an extra page view.
    window.gtag?.('config', GOOGLE_ANALYTICS_MEASUREMENT_ID, {
      update: true,
      page_location: pageLocation,
      page_referrer: pageReferrer,
    });
    window.gtag?.('event', 'page_view', {page_location: pageLocation, page_referrer: pageReferrer});
  }, [pathname]);
}

export const App: React.FC = () => {
  const location = useLocation();
  usePageViews(location.pathname);

  let path = location.pathname.replace(/\/+$/, '') || '/';
  try {
    path = decodeURI(path);
  } catch {
    // Match malformed URLs literally so they still take the normal fallback.
  }
  if (path === '/') return <Home location={location} />;

  const blog = /^\/blog(?:\/([^/]+))?$/i.exec(path);
  if (!blog) return <Redirect to="/" />;

  const postId = blog[1];
  if (postId && postId !== SEARCH_RESULTS_ANALYSIS_POST_ID) return <Redirect to="/blog" />;
  return (
    <>
      <Logo />
      <Suspense fallback={null}>{postId ? <AsyncBlogPost /> : <AsyncBlog />}</Suspense>
    </>
  );
};
