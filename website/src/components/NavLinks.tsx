import {Link} from '@tanstack/react-router';
import React from 'react';

import styles from './NavLinks.module.css';

export const NavLinks: React.FC<{readonly handleOpenModal: () => void}> = ({handleOpenModal}) => {
  return (
    <div className={styles.wrapper}>
      <button
        className={`${styles.aboutButton} ${styles.link}`}
        type="button"
        onClick={handleOpenModal}
      >
        About
      </button>
      <Link className={styles.link} to="/blog">
        Blog
      </Link>
      <a className={styles.link} href="https://github.com/jwngr/sdow">
        GitHub
      </a>
    </div>
  );
};
