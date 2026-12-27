import React, {lazy, Suspense, useEffect, useRef} from 'react';
import {BrowserRouter, Navigate, Route, Routes, useLocation} from 'react-router-dom';
import {ThemeProvider} from 'styled-components';

import {GOOGLE_ANALYTICS_MEASUREMENT_ID} from '../analytics';
import theme from '../resources/theme.json';
import {Home} from './Home';

const AsyncBlog = lazy(() => import('./blog/Blog').then((module) => ({default: module.Blog})));
const AsyncBlogPost = lazy(() =>
  import('./blog/BlogPost').then((module) => ({default: module.BlogPost}))
);

declare global {
  interface Window {
    gtag?: (...args: unknown[]) => void;
  }
}

const AnalyticsPageViews: React.FC = () => {
  const {pathname} = useLocation();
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

  return null;
};

export const App: React.FC = () => {
  return (
    <ThemeProvider theme={theme}>
      <BrowserRouter>
        <AnalyticsPageViews />
        <Routes>
          <Route path="/" element={<Home />} />
          <Route
            path="/blog"
            element={
              <Suspense fallback={null}>
                <AsyncBlog />
              </Suspense>
            }
          />
          <Route
            path="/blog/:postId"
            element={
              <Suspense fallback={null}>
                <AsyncBlogPost />
              </Suspense>
            }
          />
          {/* Redirect unmatched routes to home page, replacing history stack. */}
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </BrowserRouter>
    </ThemeProvider>
  );
};
