import {useEffect} from 'react';

// Preact leaves inline <title> elements in the body instead of updating the document head.
export function BlogTitle({postTitle}: {readonly postTitle?: string}) {
  useEffect(() => {
    const previousTitle = document.title;
    document.title = postTitle
      ? `${postTitle} | Blog | Six Degrees of Wikipedia`
      : 'Blog | Six Degrees of Wikipedia';
    return () => {
      document.title = previousTitle;
    };
  }, [postTitle]);

  return null;
}
