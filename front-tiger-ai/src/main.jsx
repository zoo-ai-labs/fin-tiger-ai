import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App.jsx';
import { locale } from './locale.js';
import './styles/tokens.css';
import './styles/global.css';

document.documentElement.lang = locale;
ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
