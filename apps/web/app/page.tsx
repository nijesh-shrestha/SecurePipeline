import Link from 'next/link';

const sections = [
  { href: '/repositories', label: 'Repositories' },
  { href: '/reports', label: 'Reports' },
  { href: '/rules', label: 'Rules' },
  { href: '/settings', label: 'Settings' },
] as const;

export default function Home() {
  return (
    <main className="landing">
      <h1>SecurePipeline</h1>
      <p>Automated DevSecOps &amp; Code Review Platform</p>
      <p className="hint">
        Bootstrap shell — the Dashboard, live agent tree, diff viewer and log
        terminal arrive in Milestone 5.
      </p>
      <nav className="sections">
        {sections.map((section) => (
          <Link key={section.href} href={section.href}>
            {section.label}
          </Link>
        ))}
      </nav>
    </main>
  );
}