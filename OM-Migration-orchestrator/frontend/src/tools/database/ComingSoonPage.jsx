import { Link } from 'react-router-dom';

export default function ComingSoonPage() {
  return (
    <div className="mx-auto flex min-h-screen max-w-3xl flex-col items-center justify-center px-4">
      <div className="card text-center">
        <p className="text-xs uppercase tracking-[0.18em] text-brand-600">Database tool</p>
        <h1 className="mt-2 text-3xl font-bold text-ink-900">Coming soon</h1>
        <p className="mt-3 text-ink-500">
          The database migration tool is not yet implemented. It will live in its own folder so it can
          be developed and troubleshot in isolation.
        </p>
        <Link to="/tools" className="btn-secondary mt-6 inline-flex">
          Back to tools
        </Link>
      </div>
    </div>
  );
}
