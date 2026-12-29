import React from 'react';
import {Link} from 'react-router-dom';

import logo from '../../images/logo.webp';
import logo2x from '../../images/logo@2x.webp';
import styles from './Logo.module.css';

export const Logo: React.FC<{readonly onClick?: React.MouseEventHandler<HTMLAnchorElement>}> = ({
  onClick,
}) => (
  <Link to="/" onClick={onClick}>
    <img
      className={styles.logoImg}
      srcSet={`${logo} 462w, ${logo2x} 924w`}
      sizes="(max-width: 600px) 280px, 800px"
      src={logo2x}
      alt="Six Degrees of Wikipedia Logo"
    />
  </Link>
);
