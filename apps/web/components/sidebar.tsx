'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';

const NAV = [
  { href: '/', label: 'Live Dashboard', icon: '◉' },
  { href: '/repositories', label: 'Repositories', icon: '⌥' },
  { href: '/rules', label: 'Security Rules', icon: '⚖' },
  { href: '/settings', label: 'Settings', icon: '⚙' },
] as const;

export function Sidebar() {
  const pathname = usePathname();
  return (
    <aside className="sidebar">
      <Link href="/" className="brand">
        <span className="brand-mark">◇</span>
        <span className="brand-name">SecurePipeline</span>
      </Link>
      <nav className="nav">
        {NAV.map((item) => {
          const active = item.href === '/' ? pathname === '/' : pathname.startsWith(item.href);
          return (
            <Link key={item.href} href={item.href} className={`nav-link${active ? ' active' : ''}`}>
              <span className="nav-icon">{item.icon}</span>
              {item.label}
            </Link>
          );
        })}
      </nav>
      <div className="sidebar-foot">
        <Link href="/reports" className="nav-link">
          Audit Reports
        </Link>
      </div>
    </aside>
  );
}
