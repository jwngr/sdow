import React from 'react';

import logo from '../../images/logo.webp';
import logo2x from '../../images/logo@2x.webp';
import {Link} from '../../navigation';
import styles from './Logo.module.css';

export const Logo: React.FC<{readonly replace?: boolean}> = ({replace}) => (
  <Link to="/" replace={replace}>
    <img
      className={styles.logoImg}
      srcSet={`${logo} 462w, ${logo2x} 924w`}
      sizes="(max-width: 600px) 280px, 800px"
      src={logo2x}
      alt="Six Degrees of Wikipedia Logo"
    />
  </Link>
);
