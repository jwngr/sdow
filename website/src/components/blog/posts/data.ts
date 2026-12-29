import {SEARCH_RESULTS_ANALYSIS_POST_ID} from '../../../resources/constants';
import {BlogPostInfo} from '../../../types';

export const SEARCH_RESULTS_ANALYSIS_POST: BlogPostInfo = {
  id: SEARCH_RESULTS_ANALYSIS_POST_ID,
  title: 'Insights On Hitler And More From The First 500,000 Searches',
  date: 'March 14, 2018',
  author: 'Jacob Wenger',
  description:
    'Delightful, curious, and amusing insights from the first 500,000 searches on Six Degrees of Wikipedia.',
};

export const BLOG_POSTS: readonly BlogPostInfo[] = [SEARCH_RESULTS_ANALYSIS_POST];
