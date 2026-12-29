import React, {useEffect, useState} from 'react';

import {getRandomWikipediaFact, getWikipediaPageUrl} from '../utils';
import {StyledTextLink} from './common/StyledTextLink';
import styles from './Loading.module.css';

export const Loading: React.FC = () => {
  const [currentFact, setCurrentFact] = useState(getRandomWikipediaFact());

  useEffect(() => {
    const interval = setInterval(() => {
      setCurrentFact(getRandomWikipediaFact());
    }, 7_000);
    return () => clearInterval(interval);
  }, []);

  // Replace page titles in the current fact with a link to the corresponding Wikipedia page.
  const factContent: React.ReactNode[] = [];
  const tokens = currentFact.split('"');
  tokens.forEach((token, i) => {
    if (i % 2 === 0) {
      // Regular text
      factContent.push(<span key={i}>{token}</span>);
    } else {
      // Wikipedia link
      // Single apostrophe is used for Wikipedia links which themselves have a double apostrophe
      // in them.
      token = token.replace(/'/g, `"`);
      factContent.push(
        <StyledTextLink key={i} text={token} href={getWikipediaPageUrl(token)} target="_blank" />
      );
    }
  });

  return (
    <div className={styles.wrapper} role="status" aria-label="Loading results">
      <div className={styles.loadingIndicator}>
        <div />
        <div />
        <div />
        <div />
      </div>
      <div className={styles.factWrapper}>{factContent}</div>
    </div>
  );
};
