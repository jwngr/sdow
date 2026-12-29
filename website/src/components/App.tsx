import {
  createRootRoute,
  createRoute,
  createRouter,
  lazyRouteComponent,
  Navigate,
  Outlet,
  RouterProvider,
  stringifySearchWith,
  useLocation,
} from '@tanstack/react-router';
import {useEffect, useRef} from 'react';

import {GOOGLE_ANALYTICS_MEASUREMENT_ID} from '../analytics';
import {Home} from './Home';

declare global {
  interface Window {
    gtag?: (...args: unknown[]) => void;
  }
}

function Root() {
  const pathname = useLocation({select: (location) => location.pathname});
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

  return <Outlet />;
}

const rootRoute = createRootRoute({
  component: Root,
  notFoundComponent: () => <Navigate to="/" replace />,
});

const homeRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/',
  component: Home,
  validateSearch: (search: Record<string, unknown>): {source?: string; target?: string} => ({
    source: typeof search.source === 'string' ? search.source : undefined,
    target: typeof search.target === 'string' ? search.target : undefined,
  }),
});

const blogRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/blog',
  component: lazyRouteComponent(() => import('./blog/Blog'), 'Blog'),
});

const postRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/blog/$postId',
  component: lazyRouteComponent(() => import('./blog/BlogPost'), 'BlogPost'),
});

const router = createRouter({
  routeTree: rootRoute.addChildren([homeRoute, blogRoute, postRoute]),
  // Wikipedia titles such as 1984 and true are plain strings, even in shared URLs.
  parseSearch: (query) => Object.fromEntries(new URLSearchParams(query)),
  stringifySearch: stringifySearchWith(String),
});

declare module '@tanstack/react-router' {
  interface Register {
    router: typeof router;
  }

  interface HistoryState {
    sdowSearch?: number;
  }
}

export const App = () => <RouterProvider router={router} />;
