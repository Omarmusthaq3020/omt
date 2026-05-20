import { Navigate, Route, Routes } from 'react-router-dom';
import GlobalLoginPage from './pages/GlobalLoginPage';
import ToolPickerPage from './pages/ToolPickerPage';
import VmMigrationPage from './tools/vm-migration/VmMigrationPage';
import AssessmentRoutes from './tools/assessment/routes';
import DatabaseRoutes from './tools/database/routes';
import { RequireAuth, RequireSubscriptionsSelected } from './shared/ProtectedRoute';

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<GlobalLoginPage />} />
      <Route
        path="/tools"
        element={
          <RequireAuth>
            <RequireSubscriptionsSelected>
              <ToolPickerPage />
            </RequireSubscriptionsSelected>
          </RequireAuth>
        }
      />
      <Route
        path="/tools/vm-migration"
        element={
          <RequireAuth>
            <RequireSubscriptionsSelected>
              <VmMigrationPage />
            </RequireSubscriptionsSelected>
          </RequireAuth>
        }
      />
      <Route
        path="/tools/assessment/*"
        element={
          <RequireAuth>
            <RequireSubscriptionsSelected>
              <AssessmentRoutes />
            </RequireSubscriptionsSelected>
          </RequireAuth>
        }
      />
      <Route
        path="/tools/database/*"
        element={
          <RequireAuth>
            <RequireSubscriptionsSelected>
              <DatabaseRoutes />
            </RequireSubscriptionsSelected>
          </RequireAuth>
        }
      />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
