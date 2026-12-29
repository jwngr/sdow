import {lazy, Suspense} from 'react';

import {Redirect} from '../../navigation';
import {Logo} from '../common/Logo';
import {SEARCH_RESULTS_ANALYSIS_POST} from './posts/data';

const AsyncSearchResultsAnalysisPost = lazy(() =>
  import('./posts/searchResultsAnalysis/SearchResultsAnalysisPost').then((module) => ({
    default: module.SearchResultsAnalysisPost,
  }))
);

export const BlogPost: React.FC<{postId: string}> = ({postId}) => {
  if (postId !== SEARCH_RESULTS_ANALYSIS_POST.id) return <Redirect to="/blog" />;

  return (
    <>
      <Logo />
      <Suspense fallback={null}>
        <AsyncSearchResultsAnalysisPost />
      </Suspense>
    </>
  );
};
