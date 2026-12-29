import 'typeface-quicksand';

import {createRoot} from 'preact/compat/client';

import './index.css';

import {App} from './components/App';

const rootDiv = document.getElementById('root');
if (!rootDiv) {
  throw new Error('Root element not found');
}

const root = createRoot(rootDiv);
root.render(<App />);
