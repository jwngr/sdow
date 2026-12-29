// D3 Category10 in degree order, without importing the full palette collection.
const colors = [
  '#1f77b4',
  '#ff7f0e',
  '#2ca02c',
  '#d62728',
  '#9467bd',
  '#8c564b',
  '#e377c2',
  '#7f7f7f',
  '#bcbd22',
  '#17becf',
];

export function degreeColor(degree: number) {
  return colors[degree % colors.length];
}
