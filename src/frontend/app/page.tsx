import Link from 'next/link';

export default function Home() {
  return (
    <main style={{ padding: '2rem', maxWidth: '1200px', margin: '0 auto' }}>
      <h1>DealFlow AI</h1>
      <p>LinkedIn conversation sync and outreach management</p>
      <nav style={{ marginTop: '2rem' }}>
        <ul style={{ listStyle: 'none', padding: 0 }}>
          <li style={{ marginBottom: '1rem' }}>
            <Link href="/conversations" style={{ color: '#0070f3', textDecoration: 'none' }}>
              Conversations
            </Link>
          </li>
        </ul>
      </nav>
    </main>
  );
}
