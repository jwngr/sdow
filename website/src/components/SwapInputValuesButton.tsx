import React from 'react';

import styles from './SwapInputValuesButton.module.css';

export const SwapInputValuesButton: React.FC<{
  readonly canSwap: boolean;
  readonly onClick: React.MouseEventHandler<SVGSVGElement>;
}> = ({canSwap, onClick}) => {
  if (!canSwap) {
    return <p className={styles.separator}>to</p>;
  }

  return (
    <svg
      className={styles.swapButton}
      viewBox="0 0 100 100"
      onClick={onClick}
      style={{padding: '10px 0'}}
    >
      <path d="M27 34H74 M61.5 21.5L74 34 61.5 46.5 M73 66H26 M38.5 53.5L26 66 38.5 78.5" />
    </svg>
  );
};
