import {Navigate, useParams} from '@tanstack/react-router';
import {lazy, Suspense} from 'react';

import {Logo} from '../common/Logo';

const AsyncSearchResultsAnalysisPost = lazy(() =>
  import('./posts/searchResultsAnalysis/SearchResultsAnalysisPost').then((module) => ({
    default: module.SearchResultsAnalysisPost,
  }))
);

export const BlogPost: React.FC = () => {
  const {postId} = useParams({from: '/blog/$postId'});

  let blogPostContent: React.ReactNode;
  switch (postId) {
    case 'search-results-analysis':
      blogPostContent = (
        <Suspense fallback={null}>
          <AsyncSearchResultsAnalysisPost />
        </Suspense>
      );
      break;
    default:
      return <Navigate to="/blog" replace />;
  }

  return (
    <>
      <Logo />
      {blogPostContent}
    </>
  );
};
