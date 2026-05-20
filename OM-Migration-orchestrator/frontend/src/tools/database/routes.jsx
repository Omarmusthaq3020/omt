import { Route, Routes } from 'react-router-dom';
import DatabaseHomePage from './DatabaseHomePage';
import OfflineMigrationPage from './offline/OfflineMigrationPage';
import OnlineComingSoonPage from './online/OnlineComingSoonPage';

export default function DatabaseRoutes() {
  return (
    <Routes>
      <Route index element={<DatabaseHomePage />} />
      <Route path="offline" element={<OfflineMigrationPage />} />
      <Route path="online" element={<OnlineComingSoonPage />} />
    </Routes>
  );
}
