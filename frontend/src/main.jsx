import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import './index.css';

const isElectronDesktop =
  typeof window !== 'undefined' &&
  Boolean(window.MinhaFinanceiraDesktop?.isDesktopApp || /Electron/i.test(navigator.userAgent || ''));

if ('serviceWorker' in navigator) {
  if (isElectronDesktop) {
    navigator.serviceWorker
      .getRegistrations()
      .then((regs) => Promise.all(regs.map((r) => r.unregister())))
      .catch(() => {});
    if ('caches' in window) {
      caches
        .keys()
        .then((keys) => Promise.all(keys.map((k) => caches.delete(k))))
        .catch(() => {});
    }
  } else if (import.meta.env.PROD) {
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {});
    });
  }
}

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
