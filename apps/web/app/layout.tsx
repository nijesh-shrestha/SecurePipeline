import type { Metadata } from 'next';
import type { ReactNode } from 'react';
import './globals.css';
import { QueryProvider } from '@/components/query-provider';
import { SocketProvider } from '@/components/socket-provider';
import { AppShell } from '@/components/app-shell';

export const metadata: Metadata = {
  title: 'SecurePipeline — DevSecOps Dashboard',
  description: 'Automated DevSecOps & Code Review Platform',
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <QueryProvider>
          <SocketProvider>
            <AppShell>{children}</AppShell>
          </SocketProvider>
        </QueryProvider>
      </body>
    </html>
  );
}
