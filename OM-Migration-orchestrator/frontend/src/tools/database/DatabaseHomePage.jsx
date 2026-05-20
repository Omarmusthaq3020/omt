import { Link, useNavigate } from 'react-router-dom';

const MODES = [
  {
    key: 'offline',
    title: 'Offline migration',
    description:
      'Dump-and-restore. Source DB is dumped via SSH, the dump file is shipped to the target, and replayed there. ' +
      'Best for one-shot cutovers where a brief application downtime is acceptable.',
    enabled: true,
    accent: 'bg-emerald-100 text-emerald-800',
    path: '/tools/database/offline',
  },
  {
    key: 'online',
    title: 'Online migration',
    description:
      'CDC / replication-based continuous migration with low downtime. Not yet implemented.',
    enabled: false,
    accent: 'bg-sky-100 text-sky-800',
    path: '/tools/database/online',
  },
];

export default function DatabaseHomePage() {
  const navigate = useNavigate();
  return (
    <div className="mx-auto max-w-6xl px-4 py-10">
      <Link to="/tools" className="text-sm text-brand-700 hover:underline">
        ← Back to tools
      </Link>
      <h1 className="mt-2 text-3xl font-bold text-ink-900">Database migration</h1>
      <p className="mt-1 text-ink-500">
        Pick the migration mode. Each mode runs as its own folder on both backend and frontend so it
        can be developed and troubleshot in isolation.
      </p>

      <div className="mt-8 grid gap-6 md:grid-cols-2">
        {MODES.map((mode) => (
          <button
            key={mode.key}
            type="button"
            disabled={!mode.enabled}
            onClick={() => mode.enabled && navigate(mode.path)}
            className={
              'card flex h-full flex-col items-start gap-3 text-left transition ' +
              (mode.enabled ? 'hover:-translate-y-1 hover:shadow-lg' : 'cursor-not-allowed opacity-60')
            }
          >
            <span className={`rounded-full px-3 py-1 text-xs font-semibold ${mode.accent}`}>
              {mode.enabled ? 'Available' : 'Coming soon'}
            </span>
            <h2 className="text-2xl font-bold text-ink-900">{mode.title}</h2>
            <p className="text-sm leading-relaxed text-ink-500">{mode.description}</p>
            {mode.enabled && (
              <span className="mt-auto text-sm font-semibold text-brand-700">Open →</span>
            )}
          </button>
        ))}
      </div>
    </div>
  );
}
