import React from 'react';

import styles from './Table.module.css';

export const Table: React.FC<{readonly headers: string[]; readonly rows: React.ReactNode[][]}> = ({
  headers,
  rows,
}) => {
  const headerRow = (
    <tr key="table-header-row">
      {headers.map((header, i) => (
        <th key={`table-row-header-col${i}`}>{header}</th>
      ))}
    </tr>
  );

  const dataRows = rows.map((row, i) => {
    return (
      <tr key={`table-row-${i}`}>
        {row.map((item, j) => (
          <td key={`table-row-${i}-col${j}`}>{item}</td>
        ))}
      </tr>
    );
  });

  return (
    <div className={styles.tableWrapper}>
      <table>
        <thead>{headerRow}</thead>
        <tbody>{dataRows}</tbody>
      </table>
    </div>
  );
};
