import React from 'react';

import styles from './StyledTextLink.module.css';

interface StyledTextLinkProps extends Pick<
  React.AnchorHTMLAttributes<HTMLAnchorElement>,
  'href' | 'target'
> {
  readonly text: string;
}

export const StyledTextLink: React.FC<StyledTextLinkProps> = ({text, href, target}) => {
  // Prevent long article names with no spaces from trailing off the page.
  const breakWord = text.length >= 50 && !text.includes(' ');
  return (
    <a className={breakWord ? styles.longLink : styles.link} href={href} target={target}>
      {text}
    </a>
  );
};
