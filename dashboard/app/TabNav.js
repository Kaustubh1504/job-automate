'use client';

import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';

// Shared tab bar across the job views. Each tab is a real route (deep-linkable,
// back/forward works); the active one is derived from the current path. Rendered
// once in the root layout, it hides itself on non-job pages (e.g. /config).
//
// The main tabs are the merged views; the per-source tables sit behind the
// Sources menu, since their roles already appear in Interns / New Grad.
const TABS = [
  { href: '/interns', label: 'Interns' },
  { href: '/newgrad', label: 'New Grad' },
  { href: '/2027', label: 'Referrals' },
];

const SOURCES = [
  { href: '/all', label: 'Main feed' },
  { href: '/jobspy', label: 'JobSpy' },
];

// Still routable, just off the menus: their scrapers are not running (Jobright
// switched off 2026-12-10 for its repeat-heavy feed), so the tables hold
// nothing new. Listed so the tab bar still shows (and offers a way back) when
// one is opened by URL.
const HIDDEN = ['/jobright', '/handshake', '/wellfound'];

const tabClass = (active) =>
  `-mb-px border-b-2 px-4 py-2 text-sm ${
    active
      ? 'border-blue-600 font-medium text-blue-600'
      : 'border-transparent text-gray-500 hover:text-gray-800'
  }`;

export default function TabNav() {
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  const menuRef = useRef(null);

  // Close the menu on navigation and on any click outside it.
  useEffect(() => setOpen(false), [pathname]);
  useEffect(() => {
    if (!open) return;
    const onClick = (e) => {
      if (!menuRef.current?.contains(e.target)) setOpen(false);
    };
    document.addEventListener('mousedown', onClick);
    return () => document.removeEventListener('mousedown', onClick);
  }, [open]);

  const routes = [...TABS, ...SOURCES].map((t) => t.href).concat(HIDDEN);
  if (!routes.includes(pathname)) return null; // only on job routes

  const source = SOURCES.find((s) => s.href === pathname);

  return (
    <div className="mb-4 flex gap-1 border-b">
      {TABS.map((t) => (
        <Link key={t.href} href={t.href} className={tabClass(pathname === t.href)}>
          {t.label}
        </Link>
      ))}

      <div ref={menuRef} className="relative ml-auto">
        <button
          type="button"
          onClick={() => setOpen((o) => !o)}
          aria-haspopup="menu"
          aria-expanded={open}
          className={tabClass(!!source)}
        >
          {source ? `Sources: ${source.label}` : 'Sources'} ▾
        </button>
        {open && (
          <div
            role="menu"
            className="absolute right-0 z-10 mt-1 w-44 rounded-md border bg-white py-1 shadow-md"
          >
            {SOURCES.map((s) => (
              <Link
                key={s.href}
                href={s.href}
                role="menuitem"
                className={`block px-3 py-1.5 text-sm hover:bg-gray-50 ${
                  pathname === s.href ? 'font-medium text-blue-600' : 'text-gray-700'
                }`}
              >
                {s.label}
              </Link>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
