import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import api, { SESSION_STORAGE_KEY, setUnauthorizedHandler } from './api';

const AuthContext = createContext(null);

const EMPTY_PROFILE = {
  authenticated: false,
  username: null,
  subscriptions: [],
  selected_source_sub: null,
  selected_target_sub: null,
};

export function AuthProvider({ children }) {
  const navigate = useNavigate();
  const [profile, setProfile] = useState(EMPTY_PROFILE);
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    const sessionId = localStorage.getItem(SESSION_STORAGE_KEY);
    if (!sessionId) {
      setProfile(EMPTY_PROFILE);
      setLoading(false);
      return EMPTY_PROFILE;
    }
    try {
      const { data } = await api.get('/api/auth/state');
      setProfile(data);
      return data;
    } catch {
      setProfile(EMPTY_PROFILE);
      return EMPTY_PROFILE;
    } finally {
      setLoading(false);
    }
  }, []);

  const handleUnauthorized = useCallback(() => {
    setProfile(EMPTY_PROFILE);
    navigate('/', { replace: true });
  }, [navigate]);

  useEffect(() => {
    setUnauthorizedHandler(handleUnauthorized);
    return () => setUnauthorizedHandler(null);
  }, [handleUnauthorized]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const setSessionId = useCallback((sessionId) => {
    if (sessionId) {
      localStorage.setItem(SESSION_STORAGE_KEY, sessionId);
    } else {
      localStorage.removeItem(SESSION_STORAGE_KEY);
    }
  }, []);

  const selectSubscriptions = useCallback(async (sourceSub, targetSub) => {
    const { data } = await api.post('/api/auth/subscriptions', {
      source_sub: sourceSub,
      target_sub: targetSub,
    });
    setProfile((prev) => ({
      ...prev,
      selected_source_sub: data.source_sub,
      selected_target_sub: data.target_sub,
    }));
    return data;
  }, []);

  const logout = useCallback(async () => {
    try {
      await api.delete('/api/auth/session');
    } catch {
      /* ignore */
    }
    setSessionId(null);
    setProfile(EMPTY_PROFILE);
    navigate('/', { replace: true });
  }, [navigate, setSessionId]);

  const value = useMemo(
    () => ({
      profile,
      loading,
      refresh,
      setSessionId,
      selectSubscriptions,
      logout,
    }),
    [profile, loading, refresh, setSessionId, selectSubscriptions, logout]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used within AuthProvider');
  return ctx;
}
