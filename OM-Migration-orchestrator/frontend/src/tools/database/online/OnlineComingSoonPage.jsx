import { Link } from 'react-router-dom';

export default function OnlineComingSoonPage() {
  return (
    <div className="mx-auto max-w-3xl px-4 py-10">
      <Link to="/tools/database" className="text-sm text-brand-700 hover:underline">
        ← Back to database modes
      </Link>
      <div className="card mt-4">
        <h1 className="text-3xl font-bold text-ink-900">Online migration — coming soon</h1>
        <p className="mt-3 text-ink-500">
          Online (CDC / replication-based) migrations are not yet implemented. They live in their own
          folder under <span className="font-mono text-sm">backend/app/tools/database/online/</span> and{' '}
          <span className="font-mono text-sm">frontend/src/tools/database/online/</span> so they can be
          built independently of the offline path.
        </p>
      </div>
    </div>
  );
}
