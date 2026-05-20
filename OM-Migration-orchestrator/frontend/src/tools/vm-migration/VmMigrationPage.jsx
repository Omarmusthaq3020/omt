import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import api from '../../shared/api';
import { useAuth } from '../../shared/AuthContext';

const INVENTORY_UI_THRESHOLD = 15;
const POLL_INTERVAL_MS = 1500;
const STATUS_POLL_MS = 2000;
const API_BASE = '/api/tools/vm-migration';

function sanitizeId(value) {
  return String(value || '').replace(/[^a-zA-Z0-9_-]/g, '_');
}

function escapeCsvCell(value) {
  const text = String(value ?? '');
  if (text.includes('"') || text.includes(',') || text.includes('\n') || text.includes('\r')) {
    return `"${text.replace(/"/g, '""')}"`;
  }
  return text;
}

export default function VmMigrationPage() {
  const { profile } = useAuth();
  const [threads, setThreads] = useState(4);
  const [resourceGroups, setResourceGroups] = useState([]);
  const [resourceGroup, setResourceGroup] = useState('');
  const [vmData, setVmData] = useState([]);
  const [inventoryHeaders, setInventoryHeaders] = useState([]);
  const [inventoryJobId, setInventoryJobId] = useState(null);
  const [inventoryLoading, setInventoryLoading] = useState(false);
  const [inventoryGenerated, setInventoryGenerated] = useState(false);
  const [generatedFileReady, setGeneratedFileReady] = useState(false);
  const [filename, setFilename] = useState('GeneratedAzureVirtualMachines.csv');
  const [search, setSearch] = useState('');
  const [statusByVm, setStatusByVm] = useState({});
  const [logs, setLogs] = useState(['> UI ready.']);
  const [isRunning, setIsRunning] = useState(false);
  const [error, setError] = useState('');
  const [inventoryChoice, setInventoryChoice] = useState(null);
  const [marketplaceModal, setMarketplaceModal] = useState(null);
  const [snapshotConfirm, setSnapshotConfirm] = useState(false);
  const [targetSnapshotCleanupReady, setTargetSnapshotCleanupReady] = useState(false);
  const [publicIpMoveReady, setPublicIpMoveReady] = useState(false);

  const inventoryPollRef = useRef(null);
  const statusPollRef = useRef(null);

  const sourceSub = profile.selected_source_sub;
  const targetSub = profile.selected_target_sub;

  const log = useCallback((message, level = 'info') => {
    const prefix = message.startsWith('[') ? '' : '> ';
    const entry = `${prefix}${message}`;
    setLogs((prev) => [...prev, JSON.stringify({ entry, level })]);
  }, []);

  const renderedLogs = useMemo(
    () =>
      logs.map((raw) => {
        try {
          const parsed = JSON.parse(raw);
          return parsed;
        } catch {
          return { entry: raw, level: 'info' };
        }
      }),
    [logs]
  );

  const loadResourceGroups = useCallback(async () => {
    try {
      setResourceGroups([]);
      const { data } = await api.get(`${API_BASE}/inventory/resource-groups`);
      setResourceGroups(data.resource_groups || []);
    } catch (err) {
      log(err?.response?.data?.detail || 'Failed to load resource groups.', 'error');
    }
  }, [log]);

  useEffect(() => {
    if (sourceSub && targetSub) loadResourceGroups();
  }, [sourceSub, targetSub, loadResourceGroups]);

  useEffect(() => () => {
    if (inventoryPollRef.current) clearInterval(inventoryPollRef.current);
    if (statusPollRef.current) clearInterval(statusPollRef.current);
  }, []);

  const pollInventoryStatus = useCallback(
    async (jobId) => {
      try {
        const { data } = await api.get(`${API_BASE}/inventory/status?job_id=${jobId}`);
        if (data.status === 'running') {
          if (data.headers?.length) setInventoryHeaders(data.headers);
          setVmData(data.rows || []);
          return;
        }
        clearInterval(inventoryPollRef.current);
        inventoryPollRef.current = null;
        setInventoryJobId(null);
        setInventoryLoading(false);

        if (data.status === 'completed') {
          setGeneratedFileReady(true);
          setInventoryHeaders(data.headers || []);
          setFilename(data.file_name || filename);
          const allRows = data.rows || [];
          const vmCount = Number(data.vm_count || allRows.length || 0);
          if (vmCount > INVENTORY_UI_THRESHOLD) {
            setInventoryChoice({ count: vmCount, rows: allRows });
          } else {
            setVmData(allRows);
            log(`${data.file_name} generated with ${vmCount} VM rows.`, 'success');
          }
        } else {
          throw new Error(data.error || 'Inventory generation failed.');
        }
      } catch (err) {
        if (inventoryPollRef.current) {
          clearInterval(inventoryPollRef.current);
          inventoryPollRef.current = null;
        }
        setInventoryJobId(null);
        setInventoryLoading(false);
        log(err?.response?.data?.detail || err.message || 'Inventory polling failed.', 'error');
      }
    },
    [filename, log]
  );

  const generateInventory = async () => {
    setError('');
    try {
      const { data } = await api.post(`${API_BASE}/inventory/generate`, {
        resource_group: resourceGroup || null,
      });
      setVmData([]);
      setInventoryHeaders(data.headers || []);
      setInventoryGenerated(true);
      setInventoryLoading(true);
      setGeneratedFileReady(false);
      setInventoryJobId(data.job_id);
      setFilename(data.file_name);
      if (inventoryPollRef.current) clearInterval(inventoryPollRef.current);
      inventoryPollRef.current = setInterval(() => pollInventoryStatus(data.job_id), POLL_INTERVAL_MS);
      log('Started loading source inventory.', 'success');
    } catch (err) {
      setInventoryLoading(false);
      log(err?.response?.data?.detail || 'Could not generate source inventory.', 'error');
    }
  };

  const downloadInventoryCsv = () => {
    if (!inventoryHeaders.length || !vmData.length) {
      log('No inventory data to download yet.', 'error');
      return;
    }
    const lines = [inventoryHeaders.map(escapeCsvCell).join(',')];
    vmData.forEach((row) => {
      lines.push(inventoryHeaders.map((h) => escapeCsvCell(row[h] || '')).join(','));
    });
    const blob = new Blob([`﻿${lines.join('\r\n')}`], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
    log('Downloaded inventory CSV.', 'success');
  };

  const uploadInventoryCsv = async (event) => {
    const [file] = event.target.files || [];
    event.target.value = '';
    if (!file) return;
    try {
      const formData = new FormData();
      formData.append('file', file);
      const { data } = await api.post(`${API_BASE}/inventory/upload`, formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
      });
      setVmData(data.rows || []);
      setInventoryHeaders(data.headers || []);
      setFilename(data.file_name || file.name);
      setInventoryGenerated(true);
      setGeneratedFileReady(true);
      log(`${data.file_name} uploaded with ${data.vm_count} VM rows.`, 'success');
    } catch (err) {
      log(err?.response?.data?.detail || 'CSV upload failed.', 'error');
    }
  };

  const updateRowCell = (rowIndex, header, value) => {
    setVmData((prev) => {
      const next = prev.slice();
      next[rowIndex] = { ...next[rowIndex], [header]: value };
      return next;
    });
  };

  const deleteRow = (rowIndex) => {
    setVmData((prev) => prev.filter((_, idx) => idx !== rowIndex));
  };

  const ensureMarketplaceTermsAccepted = useCallback(
    async (rows) => {
      if (!rows.length) return true;
      const { data } = await api.post(`${API_BASE}/marketplace/plans`, { vms: rows });
      const pending = (data.plans || []).filter((p) => !p.accepted);
      if (!pending.length) return true;
      return new Promise((resolve) => {
        setMarketplaceModal({
          plans: pending,
          onCancel: () => {
            setMarketplaceModal(null);
            resolve(false);
          },
          onAccept: async () => {
            try {
              await api.post(`${API_BASE}/marketplace/accept`, { vms: rows });
              log('Marketplace image terms accepted in target subscription.', 'success');
              setMarketplaceModal(null);
              resolve(true);
            } catch (err) {
              log(err?.response?.data?.detail || 'Could not accept Marketplace terms.', 'error');
              setMarketplaceModal(null);
              resolve(false);
            }
          },
        });
      });
    },
    [log]
  );

  const startStatusPolling = useCallback(() => {
    if (statusPollRef.current) return;
    setIsRunning(true);
    statusPollRef.current = setInterval(async () => {
      try {
        const { data } = await api.get(`${API_BASE}/status`);
        setStatusByVm(data.vms || {});
        setIsRunning(Boolean(data.is_running));
        setLogs((prev) => {
          const existing = new Set(prev);
          const next = prev.slice();
          (data.logs || []).forEach((entry) => {
            const rendered = JSON.stringify({ entry, level: 'info' });
            if (!existing.has(rendered)) {
              next.push(rendered);
              existing.add(rendered);
            }
          });
          return next;
        });
        if (!data.is_running) {
          const hasCompleted = Object.values(data.vms || {}).some((s) => s.status === 'Completed');
          setTargetSnapshotCleanupReady(hasCompleted);
          setPublicIpMoveReady(hasCompleted);
          clearInterval(statusPollRef.current);
          statusPollRef.current = null;
        }
      } catch {
        clearInterval(statusPollRef.current);
        statusPollRef.current = null;
        setIsRunning(false);
      }
    }, STATUS_POLL_MS);
  }, []);

  const startMigration = async (rowsOverride) => {
    setTargetSnapshotCleanupReady(false);
    setPublicIpMoveReady(false);
    const rows = rowsOverride || vmData;
    const ok = await ensureMarketplaceTermsAccepted(rows);
    if (!ok) {
      log('Migration cancelled before accepting Marketplace terms.', 'error');
      return;
    }
    try {
      const { data } = await api.post(`${API_BASE}/start`, { threads, vms: rows });
      log(data.status, 'success');
      startStatusPolling();
    } catch (err) {
      log(err?.response?.data?.detail || 'Could not start migration.', 'error');
    }
  };

  const cancelAll = async () => {
    try {
      await api.post(`${API_BASE}/cancel`);
      log('Cancel all requested.', 'success');
    } catch (err) {
      log(err?.response?.data?.detail || 'Could not cancel migrations.', 'error');
    }
  };

  const cancelVm = async (name) => {
    if (!name) return;
    try {
      await api.post(`${API_BASE}/cancel/${encodeURIComponent(name)}`);
      log(`Cancel requested for VM ${name}.`, 'success');
    } catch (err) {
      log(err?.response?.data?.detail || `Could not cancel VM ${name}.`, 'error');
    }
  };

  const movePublicIps = async () => {
    try {
      const { data } = await api.post(`${API_BASE}/public-ip/move`);
      const moved = (data.moved || []).length;
      const skipped = (data.skipped || []).length;
      const failed = (data.failed || []).length;
      if (failed > 0) {
        log(`Public IP move finished with ${failed} failure(s), ${moved} moved, ${skipped} skipped.`, 'error');
      } else {
        log(`Moved ${moved} Public IP(s). ${skipped} skipped.`, 'success');
      }
    } catch (err) {
      log(err?.response?.data?.detail || 'Could not move Public IPs.', 'error');
    }
  };

  const movePublicIpForVm = async (name) => {
    try {
      const { data } = await api.post(`${API_BASE}/public-ip/move/${encodeURIComponent(name)}`);
      const moved = (data.moved || []).length;
      log(`Moved ${moved} Public IP(s) for ${name}.`, 'success');
    } catch (err) {
      log(err?.response?.data?.detail || `Could not move Public IP for ${name}.`, 'error');
    }
  };

  const deleteTargetSnapshots = async () => {
    setSnapshotConfirm(false);
    try {
      const { data } = await api.post(`${API_BASE}/snapshots/delete-target`);
      const deleted = (data.deleted || []).length;
      const failed = (data.failed || []).length;
      if (failed > 0) {
        log(`Target snapshot cleanup finished with ${failed} failure(s), ${deleted} deleted.`, 'error');
      } else {
        setTargetSnapshotCleanupReady(false);
        log(`Deleted ${deleted} target snapshot(s).`, 'success');
      }
    } catch (err) {
      log(err?.response?.data?.detail || 'Could not delete target snapshots.', 'error');
    }
  };

  const orderedHeaders = useMemo(() => {
    if (!inventoryGenerated || !inventoryHeaders.length) return inventoryHeaders;
    const sourceCols = inventoryHeaders.filter((h) => !h.startsWith('TARGET_'));
    const targetCols = inventoryHeaders.filter((h) => h.startsWith('TARGET_'));
    return [...sourceCols, ...targetCols];
  }, [inventoryGenerated, inventoryHeaders]);

  const filteredRows = useMemo(() => {
    const q = search.trim().toLowerCase();
    return vmData
      .map((row, index) => ({ row, index }))
      .filter(({ row }) => !q || String(row.NAME || '').toLowerCase().includes(q));
  }, [search, vmData]);

  const canGenerate = Boolean(sourceSub && targetSub);
  const canStart = canGenerate && vmData.length > 0 && !inventoryLoading && !isRunning;

  return (
    <div className="mx-auto max-w-7xl px-4 py-10">
      <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <Link to="/tools" className="text-sm text-brand-700 hover:underline">
            ← Back to tools
          </Link>
          <h1 className="mt-2 text-3xl font-bold text-ink-900">VM Migration</h1>
          <p className="text-ink-500">
            Source: <span className="font-mono text-sm">{sourceSub}</span> → Target:{' '}
            <span className="font-mono text-sm">{targetSub}</span>
          </p>
        </div>
      </header>

      <section className="card mb-6">
        <h2 className="text-xl font-semibold text-ink-900">Configuration</h2>
        <div className="mt-4 grid gap-4 md:grid-cols-4">
          <div>
            <label className="label" htmlFor="rg-filter">Source resource group</label>
            <select
              id="rg-filter"
              className="input"
              value={resourceGroup}
              onChange={(e) => setResourceGroup(e.target.value)}
            >
              <option value="">All resource groups</option>
              {resourceGroups.map((rg) => (
                <option key={rg} value={rg}>{rg}</option>
              ))}
            </select>
          </div>
          <div>
            <label className="label" htmlFor="threads">Concurrent threads</label>
            <select
              id="threads"
              className="input"
              value={threads}
              onChange={(e) => setThreads(Number(e.target.value))}
            >
              {[2, 4, 8].map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
          </div>
          <div className="md:col-span-2 flex items-end gap-2">
            <button type="button" className="btn-secondary flex-1" onClick={generateInventory} disabled={!canGenerate || inventoryLoading}>
              {inventoryLoading ? 'Loading inventory...' : generatedFileReady ? 'Regenerate Source CSV' : 'Generate Source CSV'}
            </button>
            <button type="button" className="btn-primary flex-1" onClick={() => startMigration()} disabled={!canStart}>
              Approve and start migration
            </button>
          </div>
          <div className="md:col-span-4 flex flex-wrap gap-2">
            <button type="button" className="btn-danger" onClick={cancelAll} disabled={!isRunning}>Cancel all</button>
            <button type="button" className="btn-secondary" onClick={movePublicIps} disabled={!publicIpMoveReady || isRunning}>Move Public IPs</button>
            <button type="button" className="btn-danger" onClick={() => setSnapshotConfirm(true)} disabled={!targetSnapshotCleanupReady || isRunning}>Delete target snapshots</button>
          </div>
        </div>
      </section>

      <section className="card mb-6">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-xl font-semibold text-ink-900">Review inventory ({vmData.length})</h2>
          <div className="flex flex-wrap items-center gap-2">
            <input
              className="input w-64"
              placeholder="Search VM name..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            <button type="button" className="btn-secondary" onClick={downloadInventoryCsv} disabled={!vmData.length}>Download CSV</button>
            <label className="btn-secondary cursor-pointer">
              Upload CSV
              <input type="file" className="hidden" accept=".csv,text/csv" onChange={uploadInventoryCsv} />
            </label>
          </div>
        </div>

        <div className="mt-4 max-h-[540px] overflow-auto">
          <table className="w-full text-sm">
            <thead className="sticky top-0 bg-white/90 text-ink-500">
              <tr>
                {orderedHeaders.map((h) => (
                  <th key={h} className="border-b border-ink-200/60 px-2 py-2 text-left font-semibold">{h}</th>
                ))}
                <th className="border-b border-ink-200/60 px-2 py-2 text-left font-semibold">STATUS</th>
                <th className="border-b border-ink-200/60 px-2 py-2 text-left font-semibold">ACTION</th>
              </tr>
            </thead>
            <tbody>
              {filteredRows.length === 0 ? (
                <tr>
                  <td colSpan={orderedHeaders.length + 2} className="px-2 py-6 text-center text-ink-500">
                    Generate the source CSV to review VM details.
                  </td>
                </tr>
              ) : filteredRows.map(({ row, index }) => {
                const status = statusByVm[row.NAME] || { status: 'Pending Review', progress: 0, details: '' };
                return (
                  <tr key={sanitizeId(row.NAME || index)} className="align-top">
                    {orderedHeaders.map((header) => {
                      const isTarget = header.startsWith('TARGET_');
                      const value = row[header] || '';
                      if (header === 'TARGET_PUBLIC_IP_ENABLED') {
                        return (
                          <td key={header} className="border-b border-ink-200/60 px-2 py-2">
                            <select className="input min-w-[120px]" value={value} onChange={(e) => updateRowCell(index, header, e.target.value)}>
                              <option value="">Auto</option>
                              <option value="yes">Yes</option>
                              <option value="no">No</option>
                            </select>
                          </td>
                        );
                      }
                      if (header === 'TARGET_AVAILABILITY_ZONE') {
                        return (
                          <td key={header} className="border-b border-ink-200/60 px-2 py-2">
                            <select className="input min-w-[120px]" value={value} onChange={(e) => updateRowCell(index, header, e.target.value)}>
                              <option value="">Auto</option>
                              <option value="none">None</option>
                              <option value="1">1</option>
                              <option value="2">2</option>
                              <option value="3">3</option>
                            </select>
                          </td>
                        );
                      }
                      return (
                        <td key={header} className="border-b border-ink-200/60 px-2 py-2">
                          <input
                            className={`input min-w-[150px] ${inventoryGenerated && !isTarget ? 'bg-ink-100 text-ink-500' : ''}`}
                            value={value}
                            readOnly={inventoryGenerated && !isTarget}
                            onChange={(e) => updateRowCell(index, header, e.target.value)}
                          />
                        </td>
                      );
                    })}
                    <td className="border-b border-ink-200/60 px-2 py-2 min-w-[180px]">
                      <div className="h-2 rounded-full bg-ink-100">
                        <div className="h-2 rounded-full bg-brand-600 transition-all" style={{ width: `${status.progress || 0}%` }} />
                      </div>
                      <span className="mt-2 inline-block rounded-full bg-ink-100 px-2 py-0.5 text-xs font-semibold text-ink-700">
                        {status.status}
                      </span>
                      {status.details && <p className="mt-1 text-xs text-ink-500">{status.details}</p>}
                    </td>
                    <td className="border-b border-ink-200/60 px-2 py-2">
                      <div className="flex flex-col gap-1">
                        <button type="button" className="btn-primary text-xs px-2 py-1" onClick={() => startMigration([row])}>Migrate</button>
                        <button type="button" className="btn-secondary text-xs px-2 py-1" onClick={() => movePublicIpForVm(row.NAME)} disabled={status.status !== 'Completed'}>Move IP</button>
                        <button type="button" className="btn-danger text-xs px-2 py-1" onClick={() => cancelVm(row.NAME)}>Cancel</button>
                        <button type="button" className="btn-secondary text-xs px-2 py-1" onClick={() => deleteRow(index)}>Delete</button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <h2 className="text-xl font-semibold text-ink-900">Activity log</h2>
        <div className="mt-3 max-h-96 overflow-auto rounded-2xl bg-ink-900 p-4 font-mono text-sm text-amber-50">
          {renderedLogs.map((entry, idx) => (
            <p key={idx} className={entry.level === 'success' ? 'text-emerald-300' : entry.level === 'error' ? 'text-red-300' : ''}>
              {entry.entry}
            </p>
          ))}
        </div>
      </section>

      {error && (
        <div className="mt-4 rounded-xl border border-red-300 bg-red-50 p-3 text-sm text-red-700">{error}</div>
      )}

      {inventoryChoice && (
        <Modal title="Source inventory generated">
          <p className="mb-4 text-ink-500">
            Generated {inventoryChoice.count} VMs. Choose how you want to review and edit them.
          </p>
          <div className="flex justify-end gap-2">
            <button
              type="button"
              className="btn-secondary"
              onClick={async () => {
                try {
                  const response = await api.get(`${API_BASE}/inventory/download`, { responseType: 'blob' });
                  const url = URL.createObjectURL(response.data);
                  const link = document.createElement('a');
                  link.href = url;
                  link.download = filename;
                  document.body.appendChild(link);
                  link.click();
                  document.body.removeChild(link);
                  URL.revokeObjectURL(url);
                  setInventoryChoice(null);
                  setVmData([]);
                  log('Downloaded generated CSV. Upload back when ready.', 'success');
                } catch (err) {
                  log(err?.response?.data?.detail || 'Download failed.', 'error');
                }
              }}
            >
              Download CSV
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={() => {
                setVmData(inventoryChoice.rows);
                log(`Loaded ${inventoryChoice.count} VMs into UI for editing.`, 'success');
                setInventoryChoice(null);
              }}
            >
              Load in UI
            </button>
          </div>
        </Modal>
      )}

      {marketplaceModal && (
        <Modal title="Marketplace terms required">
          <p className="mb-3 text-ink-500">
            One or more selected VMs use Azure Marketplace images. Accept the image terms in the target subscription
            before migration can continue.
          </p>
          <ul className="mb-4 space-y-2 text-sm">
            {marketplaceModal.plans.map((plan, idx) => (
              <li key={idx} className="rounded-xl border border-ink-200/60 p-2">
                <strong>{plan.publisher} / {plan.product} / {plan.name}</strong>
                {plan.vms?.length ? <span className="ml-1 text-ink-500">- VMs: {plan.vms.join(', ')}</span> : null}
              </li>
            ))}
          </ul>
          <div className="flex justify-end gap-2">
            <button type="button" className="btn-secondary" onClick={marketplaceModal.onCancel}>Cancel</button>
            <button type="button" className="btn-primary" onClick={marketplaceModal.onAccept}>Accept and continue</button>
          </div>
        </Modal>
      )}

      {snapshotConfirm && (
        <Modal title="Delete target snapshots">
          <p className="mb-4 text-ink-500">
            Delete snapshots created in the target subscription for VMs that completed migration. Source VM disks
            and source snapshots will not be deleted.
          </p>
          <div className="flex justify-end gap-2">
            <button type="button" className="btn-secondary" onClick={() => setSnapshotConfirm(false)}>Cancel</button>
            <button type="button" className="btn-danger" onClick={deleteTargetSnapshots}>Delete target snapshots</button>
          </div>
        </Modal>
      )}
    </div>
  );
}

function Modal({ title, children }) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-ink-900/60 p-4">
      <div className="w-full max-w-lg rounded-3xl bg-white p-6 shadow-xl">
        <h3 className="mb-3 text-xl font-bold text-ink-900">{title}</h3>
        {children}
      </div>
    </div>
  );
}
