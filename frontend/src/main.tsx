import { createRoot } from 'react-dom/client';
import { lazy, Suspense } from 'react';
import '@fontsource-variable/plus-jakarta-sans';
import './styles.css';

const catalogPage = window.location.pathname.replace(/\/$/, '') === '/katalog';
const Page = catalogPage
  ? lazy(() => import('./features/catalogs/page').then(module => ({ default: module.CatalogPage })))
  : lazy(() => import('./app/App').then(module => ({ default: module.App })));
createRoot(document.getElementById('root')!).render(
  <Suspense fallback={<p role="status" className="p-5">Memuat Freight Desk…</p>}><Page /></Suspense>
);
