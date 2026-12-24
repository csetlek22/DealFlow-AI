import { Metadata } from 'next';

export const metadata: Metadata = {
  title: 'DealFlow AI',
  description: 'LinkedIn conversation sync and outreach management',
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
