import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import { installDocumentLocaleSync } from './i18n';
import { installTheme } from './theme/store';
import './styles/index.css';

installTheme();
installDocumentLocaleSync();

const container = document.getElementById('root');
if (!container) {
  throw new Error('Root element #root not found — check index.html');
}

createRoot(container).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
