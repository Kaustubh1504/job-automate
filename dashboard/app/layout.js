import './globals.css';
import Link from 'next/link';
import { Geist, Geist_Mono } from 'next/font/google';
import TabNav from './TabNav';
import { ViewerProvider } from './Viewer';
import { currentUser } from '@/lib/auth';

const geistSans = Geist({ variable: '--font-geist-sans', subsets: ['latin'] });
const geistMono = Geist_Mono({ variable: '--font-geist-mono', subsets: ['latin'] });

export const metadata = { title: 'Job Tracker' };

// SECOND_VIEWER_EMAIL (server env, kept out of git) names the second person using
// the board. Signed in as them, the job views keep their own ticks (lib/marks.js);
// everyone else -- signed in or not -- sees the owner's, as before.
async function viewerFor() {
  const user = await currentUser();
  const email = user?.email?.toLowerCase();
  return email && email === process.env.SECOND_VIEWER_EMAIL?.toLowerCase() ? 'second' : null;
}

export default async function RootLayout({ children }) {
  const viewer = await viewerFor();
  return (
    <html lang="en" className={`${geistSans.variable} ${geistMono.variable} antialiased`}>
      <body className="bg-gray-50 text-gray-900">
        <nav className="border-b bg-white">
          <div className="mx-auto flex max-w-7xl gap-6 px-4 py-3 text-sm font-medium">
            <span className="font-semibold">Job Tracker</span>
            <Link href="/interns" className="text-blue-600 hover:underline">Jobs</Link>
            <Link href="/config" className="text-blue-600 hover:underline">Config</Link>
            <Link href="/mailer" className="text-blue-600 hover:underline">Mailer</Link>
            {viewer && <span className="ml-auto text-gray-500">Your board</span>}
          </div>
        </nav>
        <main className="mx-auto max-w-7xl px-4 py-6">
          <ViewerProvider viewer={viewer}>
            <TabNav />
            {children}
          </ViewerProvider>
        </main>
      </body>
    </html>
  );
}
