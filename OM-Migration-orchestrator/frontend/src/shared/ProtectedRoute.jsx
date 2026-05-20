import { Navigate, useLocation } from 'react-router-dom';
import { useAuth } from './AuthContext';

export function RequireAuth({ children }) {
  const { profile, loading } = useAuth();
  const location = useLocation();

  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center text-ink-500">
        Loading session...
      </div>
    );
  }
  if (!profile.authenticated) {
    return <Navigate to="/" state={{ from: location }} replace />;
  }
  return children;
}

export function RequireSubscriptionsSelected({ children }) {
  const { profile } = useAuth();
  if (!profile.selected_source_sub || !profile.selected_target_sub) {
    return <Navigate to="/" replace />;
  }
  return children;
}
