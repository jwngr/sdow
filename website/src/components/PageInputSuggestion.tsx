import React from 'react';

import defaultPageThumbnail from '../images/defaultPageThumbnail.webp';
import styles from './PageInputSuggestion.module.css';

export const PageInputSuggestion: React.FC<{
  readonly title: string;
  readonly description: string;
  readonly thumbnailUrl?: string;
}> = ({title, description, thumbnailUrl}) => {
  const descriptionContent = description ? (
    <p className={styles.description}>{description}</p>
  ) : null;

  return (
    <div className={styles.wrapper}>
      <img className={styles.image} src={thumbnailUrl || defaultPageThumbnail} />
      <div className={styles.innerWrapper}>
        <p className={styles.title}>{title}</p>
        {descriptionContent}
      </div>
    </div>
  );
};
