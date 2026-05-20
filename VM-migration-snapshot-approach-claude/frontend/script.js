const API_URL = window.location.origin;

let sessionId = localStorage.getItem('azure_migration_session_id') || null;
let authState = { authenticated: false, subscriptions: [] };
let vmData = [];
let inventoryHeaders = [];
let pollingInterval = null;
let loginPoll = null;
let activeLoginId = null;
let inventoryGenerated = false;
let inventoryLoading = false;
let inventoryJobId = null;
let inventoryPoll = null;
let generatedFileReady = false;
let targetSnapshotCleanupReady = false;
let publicIpMoveReady = false;
let publicIpMoveInProgress = false;
const INVENTORY_UI_THRESHOLD = 15;

const authSummary = document.getElementById('auth-summary');
const tenantInput = document.getElementById('tenant-id');
const loginBtn = document.getElementById('login-btn');
const deviceCodeCard = document.getElementById('device-code');
const verificationLink = document.getElementById('verification-link');
const deviceCodeValue = document.getElementById('device-code-value');
const copyCodeBtn = document.getElementById('copy-code-btn');
const sourceSubscription = document.getElementById('source-subscription');
const sourceRgSelect = document.getElementById('source-rg');
const targetSubscription = document.getElementById('target-subscription');
const generateInventoryBtn = document.getElementById('generate-inventory-btn');
const startBtn = document.getElementById('start-btn');
const fileInfo = document.getElementById('file-info');
const subscriptionWarning = document.getElementById('subscription-warning');
const filenameEl = document.getElementById('filename');
const vmCountEl = document.getElementById('vm-count');
const vmTableHead = document.getElementById('vm-table-head');
const rowsContainer = document.getElementById('vm-rows');
const consoleEl = document.getElementById('console');
const vmSearchInput = document.getElementById('vm-search');
const downloadCsvBtn = document.getElementById('download-csv-btn');
const uploadCsvBtn = document.getElementById('upload-csv-btn');
const uploadCsvInput = document.getElementById('upload-csv-input');
const cancelAllBtn = document.getElementById('cancel-all-btn');
const movePublicIpsBtn = document.getElementById('move-public-ips-btn');
const deleteSnapshotsBtn = document.getElementById('delete-snapshots-btn');

window.addEventListener('load', init);

async function init() {
    bindEvents();
    await refreshAuthState();
    updateButtons();
}

function bindEvents() {
    loginBtn.addEventListener('click', startLogin);
    copyCodeBtn.addEventListener('click', copyDeviceCode);
    sourceSubscription.addEventListener('change', onSourceSubscriptionChange);
    sourceRgSelect.addEventListener('change', onSourceRgFilterChange);
    targetSubscription.addEventListener('change', updateButtons);
    generateInventoryBtn.addEventListener('click', generateInventory);
    startBtn.addEventListener('click', startMigration);
    cancelAllBtn.addEventListener('click', cancelAll);
    vmSearchInput.addEventListener('input', renderInventoryTable);
    downloadCsvBtn.addEventListener('click', downloadInventoryCsv);
    uploadCsvBtn.addEventListener('click', () => uploadCsvInput.click());
    uploadCsvInput.addEventListener('change', uploadInventoryCsv);
    movePublicIpsBtn.addEventListener('click', movePublicIpsToTarget);
    deleteSnapshotsBtn.addEventListener('click', deleteTargetSnapshots);
}

// Central fetch helper — attaches session-id header to every request if available.
// On 401, clears the expired session and resets UI so the user can sign in again.
async function apiFetch(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (sessionId) {
        headers['session-id'] = sessionId;
    }
    const response = await fetch(`${API_URL}${path}`, { ...options, headers });
    if (response.status === 401) {
        sessionId = null;
        localStorage.removeItem('azure_migration_session_id');
        authState = { authenticated: false, subscriptions: [] };
        updateAuthUI();
        log('Session expired after 24 hours. Please sign in again.', 'error');
    }
    return response;
}

async function refreshAuthState() {
    if (!sessionId) {
        updateAuthUI();
        return;
    }
    try {
        const response = await apiFetch('/auth/state');
        if (response.status === 401) return;
        authState = await response.json();
        updateAuthUI();
    } catch (error) {
        log('Backend is not reachable. Start the FastAPI server first.', 'error');
    }
}

function updateAuthUI() {
    if (authState.authenticated) {
        authSummary.textContent = `${authState.username || 'Signed in'} (${authState.subscriptions.length} subscriptions)`;
        populateSubscriptionOptions();
        deviceCodeCard.classList.add('hidden');
        if ((authState.subscriptions || []).length === 0) {
            const requestedTenant = authState.requested_tenant_id || 'the selected tenant';
            subscriptionWarning.textContent =
                `Authenticated successfully, but no subscriptions are accessible in ${requestedTenant}. ` +
                'Check RBAC access, tenant selection, and whether your account is assigned to any Azure subscription in that tenant.';
            subscriptionWarning.classList.remove('hidden');
            log(`Authenticated successfully, but no accessible subscriptions were found in ${requestedTenant}.`, 'error');
        } else if (authState.tenant_context_warning) {
            subscriptionWarning.textContent = authState.tenant_context_warning;
            subscriptionWarning.classList.remove('hidden');
            log(authState.tenant_context_warning, 'success');
        } else if (authState.tenant_filter_warning) {
            subscriptionWarning.textContent = authState.tenant_filter_warning;
            subscriptionWarning.classList.remove('hidden');
            log(authState.tenant_filter_warning, 'error');
        } else {
            subscriptionWarning.classList.add('hidden');
            subscriptionWarning.textContent = '';
        }
    } else {
        authSummary.textContent = 'Not signed in';
        sourceSubscription.innerHTML = '<option value="">Sign in first</option>';
        targetSubscription.innerHTML = '<option value="">Sign in first</option>';
        subscriptionWarning.classList.add('hidden');
        subscriptionWarning.textContent = '';
    }
    updateButtons();
}

function populateSubscriptionOptions() {
    const placeholder = '<option value="">Select a subscription</option>';
    sourceSubscription.innerHTML = placeholder;
    targetSubscription.innerHTML = placeholder;

    authState.subscriptions.forEach((subscription) => {
        const sourceOption = document.createElement('option');
        sourceOption.value = subscription.id;
        sourceOption.textContent = `${subscription.name} (${subscription.id})`;
        sourceSubscription.appendChild(sourceOption);

        const targetOption = document.createElement('option');
        targetOption.value = subscription.id;
        targetOption.textContent = `${subscription.name} (${subscription.id})`;
        targetSubscription.appendChild(targetOption);
    });
}

async function startLogin() {
    try {
        sessionId = null;
        localStorage.removeItem('azure_migration_session_id');
        authState = { authenticated: false, subscriptions: [] };
        updateAuthUI();

        const response = await apiFetch('/auth/device-code', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ tenant_id: tenantInput.value.trim() || null })
        });
        const data = await parseResponse(response);
        if (!response.ok) {
            throw new Error(data.detail || 'Could not start device-code login.');
        }

        verificationLink.href = data.verification_uri;
        verificationLink.textContent = data.verification_uri;
        deviceCodeValue.textContent = data.user_code;
        deviceCodeCard.classList.remove('hidden');
        log('Device-code login started. Open the sign-in link and enter the code.', 'success');

        if (loginPoll) {
            clearInterval(loginPoll);
        }
        activeLoginId = data.login_id;
        loginPoll = setInterval(() => pollLogin(data.login_id), 4000);
    } catch (error) {
        log(error.message, 'error');
    }
}

async function pollLogin(loginId) {
    if (!activeLoginId || loginId !== activeLoginId) {
        return;
    }
    try {
        const response = await apiFetch(`/auth/device-code/poll?login_id=${loginId}`);
        const data = await parseResponse(response);
        if (!response.ok) {
            if (response.status === 404 && authState.authenticated && activeLoginId !== loginId) {
                return;
            }
            throw new Error(data.detail || `Login polling failed with HTTP ${response.status}`);
        }
        if (data.authenticated) {
            clearInterval(loginPoll);
            loginPoll = null;
            activeLoginId = null;
            // Persist the session token so it survives page reloads within the 24-hour TTL
            sessionId = data.session_id;
            localStorage.setItem('azure_migration_session_id', sessionId);
            authState = data.profile;
            updateAuthUI();
            log(`Login completed for ${data.profile.username}.`, 'success');
            return;
        }
        if (data.status === 'pending' || data.status === 'slow_down') {
            return;
        }
    } catch (error) {
        if (activeLoginId !== loginId) {
            return;
        }
        clearInterval(loginPoll);
        loginPoll = null;
        activeLoginId = null;
        log(`Login polling failed. ${error.message}`, 'error');
    }
}

async function copyDeviceCode() {
    try {
        await navigator.clipboard.writeText(deviceCodeValue.textContent.trim());
        log('Device code copied to clipboard.', 'success');
    } catch (error) {
        log('Could not copy the device code.', 'error');
    }
}

function onSourceSubscriptionChange() {
    vmData = [];
    inventoryHeaders = [];
    inventoryGenerated = false;
    inventoryLoading = false;
    targetSnapshotCleanupReady = false;
    publicIpMoveReady = false;
    inventoryJobId = null;
    if (inventoryPoll) {
        clearInterval(inventoryPoll);
        inventoryPoll = null;
    }
    generatedFileReady = false;
    renderInventoryTable();
    fileInfo.classList.add('hidden');
    generateInventoryBtn.classList.remove('generated');
    generateInventoryBtn.textContent = 'Generate Source CSV';
    if (sourceSubscription.value) {
        loadSourceResourceGroups();
    } else {
        sourceRgSelect.innerHTML = '<option value="">All resource groups</option>';
    }
    updateButtons();
}

function onSourceRgFilterChange() {
    vmData = [];
    inventoryHeaders = [];
    inventoryGenerated = false;
    inventoryLoading = false;
    targetSnapshotCleanupReady = false;
    publicIpMoveReady = false;
    inventoryJobId = null;
    if (inventoryPoll) {
        clearInterval(inventoryPoll);
        inventoryPoll = null;
    }
    generatedFileReady = false;
    renderInventoryTable();
    fileInfo.classList.add('hidden');
    generateInventoryBtn.classList.remove('generated');
    generateInventoryBtn.textContent = 'Generate Source CSV';
    updateButtons();
}

async function loadSourceResourceGroups() {
    try {
        sourceRgSelect.innerHTML = '<option value="">Loading...</option>';
        const response = await apiFetch(
            `/inventory/resource-groups?source_sub=${encodeURIComponent(sourceSubscription.value)}`
        );
        const data = await parseResponse(response);
        if (!response.ok) {
            throw new Error(data.detail || 'Could not load source resource groups.');
        }
        sourceRgSelect.innerHTML = '<option value="">All resource groups</option>';
        (data.resource_groups || []).forEach((rg) => {
            const option = document.createElement('option');
            option.value = rg;
            option.textContent = rg;
            sourceRgSelect.appendChild(option);
        });
    } catch (error) {
        sourceRgSelect.innerHTML = '<option value="">All resource groups</option>';
        log(error.message, 'error');
    }
}

function updateButtons() {
    const canGenerate = authState.authenticated && Boolean(sourceSubscription.value);
    const canStart = authState.authenticated && Boolean(sourceSubscription.value) && Boolean(targetSubscription.value) && vmData.length > 0 && !inventoryLoading;
    const canDownload = generatedFileReady || (inventoryHeaders.length > 0 && vmData.length > 0);
    const isRunning = pollingInterval !== null;
    generateInventoryBtn.disabled = !canGenerate;
    startBtn.disabled = !canStart || isRunning;
    cancelAllBtn.disabled = !isRunning;
    downloadCsvBtn.disabled = !canDownload;
    movePublicIpsBtn.disabled = isRunning || !publicIpMoveReady;
    deleteSnapshotsBtn.disabled = isRunning || !targetSnapshotCleanupReady;
}

async function generateInventory() {
    try {
        const response = await apiFetch('/inventory/generate', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                source_sub: sourceSubscription.value,
                resource_group: sourceRgSelect.value || null
            })
        });
        const data = await parseResponse(response);
        if (!response.ok) {
            throw new Error(data.detail || 'Could not generate source inventory.');
        }

        vmData = [];
        inventoryHeaders = data.headers;
        inventoryGenerated = true;
        inventoryLoading = true;
        generatedFileReady = false;
        inventoryJobId = data.job_id;
        if (inventoryPoll) {
            clearInterval(inventoryPoll);
        }
        inventoryPoll = setInterval(() => pollInventoryStatus(data.job_id), 1500);
        filenameEl.textContent = data.file_name;
        vmCountEl.textContent = '0';
        fileInfo.classList.remove('hidden');
        renderInventoryTable();
        updateButtons();
        generateInventoryBtn.classList.remove('generated');
        generateInventoryBtn.textContent = 'Loading inventory...';
        log(`Started loading source inventory. Rows will appear as they are discovered.`, 'success');
    } catch (error) {
        inventoryLoading = false;
        log(error.message, 'error');
    }
}

async function pollInventoryStatus(jobId) {
    if (!inventoryJobId || inventoryJobId !== jobId) {
        return;
    }
    try {
        const response = await apiFetch(`/inventory/status?job_id=${jobId}`);
        const data = await parseResponse(response);
        if (!response.ok) {
            throw new Error(data.detail || 'Inventory status check failed.');
        }

        if (data.status === 'running') {
            generateInventoryBtn.textContent = `Loading inventory... ${data.processed}/${data.total || '?'}`;
            const partialRows = data.rows || [];
            if (data.headers && data.headers.length) {
                inventoryHeaders = data.headers;
            }
            vmData = partialRows;
            vmCountEl.textContent = String(partialRows.length);
            renderInventoryTable();
            return;
        }

        clearInterval(inventoryPoll);
        inventoryPoll = null;
        inventoryJobId = null;
        inventoryLoading = false;
        updateButtons();

        if (data.status === 'completed') {
            generatedFileReady = true;
            generateInventoryBtn.classList.add('generated');
            generateInventoryBtn.textContent = 'Source CSV Generated';
            const allRows = data.rows || [];
            const vmCount = Number(data.vm_count || allRows.length || 0);
            vmCountEl.textContent = String(vmCount);
            inventoryHeaders = data.headers || inventoryHeaders;
            filenameEl.textContent = data.file_name || filenameEl.textContent;

            if (vmCount > INVENTORY_UI_THRESHOLD) {
                const choice = await showInventoryChoiceDialog(vmCount);
                if (choice === 'load') {
                    vmData = allRows;
                    renderInventoryTable();
                    log(`${data.file_name} generated with ${vmCount} VMs and loaded in UI.`, 'success');
                } else {
                    vmData = [];
                    renderInventoryTable();
                    log(`${data.file_name} generated with ${vmCount} VMs. Downloading CSV for bulk editing.`, 'success');
                    await downloadGeneratedCsvFromBackend(data.file_name || 'GeneratedAzureVirtualMachines.csv');
                }
            } else {
                vmData = allRows;
                renderInventoryTable();
                log(`${data.file_name} generated from source subscription with ${vmCount} VM rows. Review target fields and edit if needed.`, 'success');
            }
            updateButtons();
        } else {
            generateInventoryBtn.classList.remove('generated');
            generateInventoryBtn.textContent = 'Generate Source CSV';
            throw new Error(data.error || 'Inventory generation failed.');
        }
    } catch (error) {
        if (inventoryPoll) {
            clearInterval(inventoryPoll);
            inventoryPoll = null;
        }
        inventoryJobId = null;
        inventoryLoading = false;
        generateInventoryBtn.classList.remove('generated');
        generateInventoryBtn.textContent = 'Generate Source CSV';
        updateButtons();
        log(error.message, 'error');
    }
}

function escapeCsvCell(value) {
    const text = String(value ?? '');
    if (text.includes('"') || text.includes(',') || text.includes('\n') || text.includes('\r')) {
        return `"${text.replace(/"/g, '""')}"`;
    }
    return text;
}

function downloadInventoryCsv() {
    if (inventoryHeaders.length > 0 && vmData.length > 0) {
        const lines = [];
        lines.push(inventoryHeaders.map(escapeCsvCell).join(','));
        vmData.forEach((row) => {
            lines.push(inventoryHeaders.map((header) => escapeCsvCell(row[header] || '')).join(','));
        });
        const csvText = lines.join('\r\n');
        const blob = new Blob([`\uFEFF${csvText}`], { type: 'text/csv;charset=utf-8;' });
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = filenameEl.textContent || 'GeneratedAzureVirtualMachines.csv';
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        URL.revokeObjectURL(url);
        log('Downloaded inventory CSV from the current table.', 'success');
        return;
    }

    if (generatedFileReady) {
        downloadGeneratedCsvFromBackend(filenameEl.textContent || 'GeneratedAzureVirtualMachines.csv');
        return;
    }

    log('No inventory data to download yet.', 'error');
}

async function uploadInventoryCsv(event) {
    const [file] = event.target.files || [];
    if (!file) {
        return;
    }
    uploadCsvInput.value = '';

    try {
        const formData = new FormData();
        formData.append('file', file);
        const response = await apiFetch('/inventory/upload', {
            method: 'POST',
            body: formData
        });
        const data = await parseResponse(response);
        if (!response.ok) {
            throw new Error(data.detail || 'CSV upload failed.');
        }

        if (inventoryPoll) {
            clearInterval(inventoryPoll);
            inventoryPoll = null;
        }
        inventoryJobId = null;
        inventoryLoading = false;
        inventoryGenerated = true;
        generatedFileReady = true;
        targetSnapshotCleanupReady = false;
        publicIpMoveReady = false;
        vmData = data.rows || [];
        inventoryHeaders = data.headers || inventoryHeaders;
        filenameEl.textContent = data.file_name || file.name;
        vmCountEl.textContent = String(data.vm_count || vmData.length);
        fileInfo.classList.remove('hidden');
        generateInventoryBtn.classList.remove('generated');
        generateInventoryBtn.textContent = 'Generate Source CSV';
        renderInventoryTable();
        updateButtons();
        log(`${filenameEl.textContent} uploaded with ${vmData.length} VM rows. Review and migrate.`, 'success');
    } catch (error) {
        log(error.message, 'error');
    }
}

async function downloadGeneratedCsvFromBackend(preferredFileName) {
    try {
        const response = await apiFetch('/inventory/download');
        if (!response.ok) {
            const data = await parseResponse(response);
            throw new Error(data.detail || 'Could not download generated CSV.');
        }
        const blob = await response.blob();
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = preferredFileName || 'GeneratedAzureVirtualMachines.csv';
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        URL.revokeObjectURL(url);
        log('Downloaded generated inventory CSV.', 'success');
    } catch (error) {
        log(error.message, 'error');
    }
}

function renderInventoryTable() {
    vmTableHead.innerHTML = '';
    rowsContainer.innerHTML = '';

    if (!vmData.length || !inventoryHeaders.length) {
        rowsContainer.innerHTML = '<tr id="empty-state"><td colspan="2">Generate the source CSV to review VM details.</td></tr>';
        return;
    }

    // If inventory was generated, show all source columns first and TARGET_ columns at the end.
    let orderedHeaders = inventoryHeaders.slice();
    if (inventoryGenerated && inventoryHeaders.length) {
        const sourceHeaders = inventoryHeaders.filter((h) => !h.startsWith('TARGET_'));
        const targetHeaders = inventoryHeaders.filter((h) => h.startsWith('TARGET_'));
        orderedHeaders = [...sourceHeaders, ...targetHeaders];
    }

    const headRow = document.createElement('tr');
    orderedHeaders.forEach((header) => {
        const th = document.createElement('th');
        th.textContent = header;
        headRow.appendChild(th);
    });
    const statusTh = document.createElement('th');
    statusTh.textContent = 'STATUS';
    headRow.appendChild(statusTh);
    const actionTh = document.createElement('th');
    actionTh.textContent = 'ACTION';
    headRow.appendChild(actionTh);
    vmTableHead.appendChild(headRow);

    const query = (vmSearchInput.value || '').trim().toLowerCase();
    const indexedRows = vmData
        .map((row, index) => ({ row, index }))
        .filter(({ row }) => {
            if (!query) return true;
            return String(row.NAME || '').toLowerCase().includes(query);
        });

    if (!indexedRows.length) {
        rowsContainer.innerHTML = '<tr id="empty-state"><td colspan="2">No VMs match the current search.</td></tr>';
        return;
    }

    indexedRows.forEach(({ row, index: rowIndex }) => {
        const tr = document.createElement('tr');
        tr.id = `vm-${sanitizeId(row.NAME || `row-${rowIndex}`)}`;

        const iterateHeaders = inventoryGenerated ? orderedHeaders : inventoryHeaders;
        iterateHeaders.forEach((header) => {
            const td = document.createElement('td');
            if (header === 'TARGET_PUBLIC_IP_ENABLED') {
                const select = document.createElement('select');
                select.className = 'cell-input';
                const current = (row[header] || '').toString().toLowerCase();
                const options = [
                    { value: '', label: 'Auto' },
                    { value: 'yes', label: 'Yes' },
                    { value: 'no', label: 'No' },
                ];
                options.forEach((opt) => {
                    const option = document.createElement('option');
                    option.value = opt.value;
                    option.textContent = opt.label;
                    if (current === opt.value) option.selected = true;
                    select.appendChild(option);
                });
                select.addEventListener('change', (event) => {
                    vmData[rowIndex][header] = event.target.value;
                });
                td.appendChild(select);
            } else if (header === 'TARGET_AVAILABILITY_ZONE') {
                const select = document.createElement('select');
                select.className = 'cell-input';
                const current = (row[header] || '').toString().toLowerCase();
                const options = [
                    { value: '', label: 'Auto (use source)' },
                    { value: 'none', label: 'None (regional)' },
                    { value: '1', label: '1' },
                    { value: '2', label: '2' },
                    { value: '3', label: '3' },
                ];
                options.forEach((opt) => {
                    const option = document.createElement('option');
                    option.value = opt.value;
                    option.textContent = opt.label;
                    if (current === opt.value) option.selected = true;
                    select.appendChild(option);
                });
                select.addEventListener('change', (event) => {
                    vmData[rowIndex][header] = event.target.value;
                });
                td.appendChild(select);
            } else {
                const input = document.createElement('input');
                input.className = 'cell-input';
                input.value = row[header] || '';
                // With target-model editing, all source columns are locked and only TARGET_* columns are editable.
                if (inventoryGenerated && !header.startsWith('TARGET_')) {
                    input.readOnly = true;
                    input.classList.add('locked-input');
                    input.title = 'Source value (locked)';
                }
                if (header === 'TARGET_VM_NAME') {
                    input.placeholder = 'Optional: new VM name in target';
                }
                if (header === 'TARGET_SUBNET') {
                    input.placeholder = 'Optional: target subnet';
                }
                if (header === 'TARGET_PRIVATE_IP_ADDRESS') {
                    input.placeholder = 'Optional: target private IP';
                }
                if (header === 'TARGET_PUBLIC_IP_ADDRESS') {
                    input.placeholder = 'Optional: target public IP hint';
                }
                if (header === 'TARGET_AVAILABILITY_ZONE') {
                    input.placeholder = 'Optional: e.g. 1 or 1,2';
                }
                if (header === 'TARGET_TAGS') {
                    input.placeholder = 'Optional JSON tags, e.g. {"env":"prod"}';
                }
                input.addEventListener('input', (event) => {
                    vmData[rowIndex][header] = event.target.value;
                });
                td.appendChild(input);
            }
            tr.appendChild(td);
        });

        const statusTd = document.createElement('td');
        statusTd.innerHTML = `
            <div class="progress-container"><div class="progress-bar" style="width: 0%"></div></div>
            <span class="status-badge">Pending Review</span>
            <small class="details"></small>
        `;
        tr.appendChild(statusTd);

        const actionTd = document.createElement('td');
        actionTd.className = 'action-cell';
        const migrateBtn = document.createElement('button');
        migrateBtn.type = 'button';
        migrateBtn.className = 'row-migrate-btn';
        migrateBtn.textContent = 'Migrate';
        // Enable when authenticated; subscriptions check happens on click
        migrateBtn.disabled = !authState.authenticated;
        migrateBtn.addEventListener('click', () => migrateSingleVm(rowIndex));
        actionTd.appendChild(migrateBtn);

        const moveIpBtn = document.createElement('button');
        moveIpBtn.type = 'button';
        moveIpBtn.className = 'secondary row-public-ip-btn';
        moveIpBtn.textContent = 'Move IP';
        moveIpBtn.disabled = true;
        moveIpBtn.dataset.vmName = row.NAME || '';
        moveIpBtn.addEventListener('click', () => movePublicIpForVm(row.NAME || ''));
        actionTd.appendChild(moveIpBtn);

        const cancelBtn = document.createElement('button');
        cancelBtn.type = 'button';
        cancelBtn.className = 'row-cancel-btn';
        cancelBtn.textContent = 'Cancel';
        cancelBtn.dataset.vmName = row.NAME || '';
        cancelBtn.addEventListener('click', () => cancelVm(row.NAME || ''));
        actionTd.appendChild(cancelBtn);

        const deleteBtn = document.createElement('button');
        deleteBtn.type = 'button';
        deleteBtn.className = 'secondary row-delete-btn';
        deleteBtn.textContent = 'Delete';
        deleteBtn.addEventListener('click', () => deleteRow(rowIndex));
        actionTd.appendChild(deleteBtn);
        tr.appendChild(actionTd);
        rowsContainer.appendChild(tr);
    });
}

function deleteRow(rowIndex) {
    const removedVm = vmData[rowIndex];
    vmData.splice(rowIndex, 1);
    renderInventoryTable();
    updateButtons();
    if (removedVm && removedVm.NAME) {
        log(`Removed ${removedVm.NAME} from the migration list.`, 'success');
    }
}

async function migrateSingleVm(rowIndex) {
    const row = vmData[rowIndex];
    if (!row) {
        log('Selected VM row is no longer available.', 'error');
        return;
    }
    if (!(sourceSubscription.value && targetSubscription.value)) {
        log('Select source and target subscriptions before migrating a VM.', 'error');
        return;
    }

    try {
        targetSnapshotCleanupReady = false;
        publicIpMoveReady = false;
        updateButtons();
        const marketplaceReady = await ensureMarketplaceTermsAccepted([row]);
        if (!marketplaceReady) {
            log('Migration cancelled before accepting Marketplace terms.', 'error');
            return;
        }

        const response = await apiFetch('/start', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                source_sub: sourceSubscription.value,
                target_sub: targetSubscription.value,
                threads: Number(document.getElementById('threads').value),
                vms: [row]
            })
        });
        const data = await parseResponse(response);
        if (!response.ok) {
            throw new Error(data.detail || 'Could not start single VM migration.');
        }

        log(`Started migration for ${row.NAME || 'selected VM'}.`, 'success');
        startPolling();
    } catch (error) {
        log(error.message, 'error');
    }
}

function sanitizeId(value) {
    return value.replace(/[^a-zA-Z0-9_-]/g, '_');
}

async function startMigration() {
    try {
        targetSnapshotCleanupReady = false;
        publicIpMoveReady = false;
        updateButtons();
        const marketplaceReady = await ensureMarketplaceTermsAccepted(vmData);
        if (!marketplaceReady) {
            log('Migration cancelled before accepting Marketplace terms.', 'error');
            return;
        }

        const response = await apiFetch('/start', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                source_sub: sourceSubscription.value,
                target_sub: targetSubscription.value,
                threads: Number(document.getElementById('threads').value),
                vms: vmData
            })
        });
        const data = await parseResponse(response);
        if (!response.ok) {
            throw new Error(data.detail || 'Could not start migration.');
        }

        log(data.status, 'success');
        startPolling();
    } catch (error) {
        log(error.message, 'error');
    }
}

async function deleteTargetSnapshots() {
    const confirmed = await showSnapshotCleanupDialog();
    if (!confirmed) {
        return;
    }

    try {
        deleteSnapshotsBtn.disabled = true;
        log('Deleting target snapshots...', 'success');
        const response = await apiFetch('/snapshots/delete-target', { method: 'POST' });
        const data = await parseResponse(response);
        if (!response.ok) {
            throw new Error(data.detail || 'Could not delete target snapshots.');
        }

        const deletedCount = (data.deleted || []).length;
        const missingCount = (data.missing || []).length;
        const failedCount = (data.failed || []).length;
        if (failedCount > 0) {
            log(`Target snapshot cleanup finished with ${failedCount} failure(s), ${deletedCount} deleted.`, 'error');
        } else {
            targetSnapshotCleanupReady = false;
            log(`Deleted ${deletedCount} target snapshot(s).`, 'success');
        }
        updateButtons();
    } catch (error) {
        log(error.message, 'error');
        updateButtons();
    }
}

async function movePublicIpsToTarget() {
    publicIpMoveInProgress = true;
    startPolling();
    try {
        movePublicIpsBtn.disabled = true;
        log('Detaching, moving, and attaching source Public IPs to target VMs...', 'success');
        const response = await apiFetch('/public-ip/move', { method: 'POST' });
        const data = await parseResponse(response);
        if (!response.ok) {
            throw new Error(data.detail || 'Could not move Public IPs.');
        }

        logPublicIpMoveResult(data);
        updateButtons();
    } catch (error) {
        log(error.message, 'error');
        updateButtons();
    } finally {
        publicIpMoveInProgress = false;
    }
}

async function movePublicIpForVm(vmName) {
    if (!vmName) {
        log('Cannot move Public IP: VM name is missing.', 'error');
        return;
    }
    publicIpMoveInProgress = true;
    startPolling();
    try {
        log(`Detaching, moving, and attaching source Public IP to target VM for ${vmName}...`, 'success');
        const response = await apiFetch(`/public-ip/move/${encodeURIComponent(vmName)}`, { method: 'POST' });
        const data = await parseResponse(response);
        if (!response.ok) {
            throw new Error(data.detail || `Could not move Public IP for ${vmName}.`);
        }

        logPublicIpMoveResult(data);
    } catch (error) {
        log(error.message, 'error');
    } finally {
        publicIpMoveInProgress = false;
    }
}

function logPublicIpMoveResult(data) {
    const movedCount = (data.moved || []).length;
    const skippedCount = (data.skipped || []).length;
    const failedCount = (data.failed || []).length;
    if (failedCount > 0) {
        log(`Public IP move finished with ${failedCount} failure(s), ${movedCount} moved, ${skippedCount} skipped.`, 'error');
        (data.failed || []).slice(0, 5).forEach((item) => {
            log(`${item.vm || 'VM'}: ${item.error || 'Public IP move failed.'}`, 'error');
        });
        return;
    }
    (data.skipped || []).slice(0, 5).forEach((item) => {
        log(`${item.vm || 'VM'} skipped: ${item.reason || 'No Public IP move was needed.'}`, 'success');
    });
    log(`Moved ${movedCount} Public IP(s) to target VM(s). ${skippedCount} skipped.`, 'success');
}

async function cancelAll() {
    try {
        const response = await apiFetch('/cancel', { method: 'POST' });
        const data = await parseResponse(response);
        if (!response.ok) {
            throw new Error(data.detail || 'Could not cancel migrations.');
        }
        log('Cancel all requested. Running VMs will stop after their current operation completes.', 'success');
        updateButtons();
    } catch (error) {
        log(error.message, 'error');
    }
}

async function cancelVm(vmName) {
    if (!vmName) {
        log('Cannot cancel: VM name is missing.', 'error');
        return;
    }
    try {
        const response = await apiFetch(`/cancel/${encodeURIComponent(vmName)}`, { method: 'POST' });
        const data = await parseResponse(response);
        if (!response.ok) {
            throw new Error(data.detail || `Could not cancel VM ${vmName}.`);
        }
        log(`Cancel requested for VM ${vmName}.`, 'success');
    } catch (error) {
        log(error.message, 'error');
    }
}

function startPolling() {
    if (pollingInterval) {
        clearInterval(pollingInterval);
    }
    pollingInterval = setInterval(updateStatus, 2000);
    updateButtons();
}

async function updateStatus() {
    try {
        const response = await apiFetch('/status');
        const data = await response.json();

        const statuses = Object.entries(data.vms);
        statuses.forEach(([name, status]) => {
            const row = document.getElementById(`vm-${sanitizeId(name)}`);
            if (!row) {
                return;
            }

            row.querySelector('.progress-bar').style.width = `${status.progress}%`;
            row.querySelector('.status-badge').textContent = status.status;
            row.querySelector('.details').textContent = status.details || '';
            const moveIpBtn = row.querySelector('.row-public-ip-btn');
            if (moveIpBtn) {
                moveIpBtn.disabled = status.status !== 'Completed';
            }
            row.querySelector('.status-badge').className = 'status-badge';
            if (status.status === 'Completed') {
                row.querySelector('.status-badge').classList.add('status-completed');
            } else if (status.status === 'Skipped') {
                row.querySelector('.status-badge').classList.add('status-skipped');
            } else if (status.status === 'Error') {
                row.querySelector('.status-badge').classList.add('status-error');
            } else if (status.status === 'Cancelled') {
                row.querySelector('.status-badge').classList.add('status-cancelled');
            } else if (status.status !== 'Pending Review') {
                row.querySelector('.status-badge').classList.add('status-running');
            }
        });

        const existingLogs = new Set(Array.from(consoleEl.querySelectorAll('p')).map((item) => item.textContent));
        data.logs.forEach((entry) => {
            const rendered = entry.startsWith('[') ? entry : `> ${entry}`;
            if (!existingLogs.has(rendered)) {
                log(entry);
            }
        });

        if (!data.is_running && statuses.length > 0 && !publicIpMoveInProgress) {
            targetSnapshotCleanupReady = statuses.some(([, status]) => status.status === 'Completed');
            publicIpMoveReady = targetSnapshotCleanupReady;
            clearInterval(pollingInterval);
            pollingInterval = null;
            updateButtons();
        }
    } catch (error) {
        clearInterval(pollingInterval);
        pollingInterval = null;
        log('Status polling failed.', 'error');
    }
}

function log(message, type = '') {
    const paragraph = document.createElement('p');
    paragraph.textContent = message.startsWith('[') ? message : `> ${message}`;
    if (type === 'success') {
        paragraph.classList.add('log-success');
    }
    if (type === 'error') {
        paragraph.classList.add('log-error');
    }
    consoleEl.appendChild(paragraph);
    consoleEl.scrollTop = consoleEl.scrollHeight;
}

async function parseResponse(response) {
    const text = await response.text();
    try {
        return JSON.parse(text);
    } catch (error) {
        return { detail: text || `HTTP ${response.status}` };
    }
}

function showInventoryChoiceDialog(vmCount) {
    return new Promise((resolve) => {
        const modal = document.getElementById('inventory-choice-modal');
        const messageEl = document.getElementById('inventory-choice-message');
        const downloadBtn = document.getElementById('inventory-choice-download');
        const loadBtn = document.getElementById('inventory-choice-load');

        if (!modal || !messageEl || !downloadBtn || !loadBtn) {
            log('Inventory choice dialog is missing from the page. Refresh the browser and try again.', 'error');
            resolve('download');
            return;
        }

        messageEl.textContent =
            `Generated ${vmCount} VMs. Choose how you want to review and edit them.`;

        const cleanup = () => {
            modal.classList.add('hidden');
            downloadBtn.removeEventListener('click', onDownload);
            loadBtn.removeEventListener('click', onLoad);
        };
        const onDownload = () => { cleanup(); resolve('download'); };
        const onLoad = () => { cleanup(); resolve('load'); };

        downloadBtn.addEventListener('click', onDownload);
        loadBtn.addEventListener('click', onLoad);
        modal.classList.remove('hidden');
    });
}

async function ensureMarketplaceTermsAccepted(rows) {
    const selectedRows = rows || [];
    if (!selectedRows.length) {
        return true;
    }

    const payload = {
        source_sub: sourceSubscription.value,
        target_sub: targetSubscription.value,
        vms: selectedRows
    };

    const plansResponse = await apiFetch('/marketplace/plans', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    const plansData = await parseResponse(plansResponse);
    if (!plansResponse.ok) {
        throw new Error(plansData.detail || 'Could not check Marketplace image terms.');
    }

    const pendingPlans = (plansData.plans || []).filter((plan) => !plan.accepted);
    if (!pendingPlans.length) {
        return true;
    }

    const agreed = await showMarketplaceTermsDialog(pendingPlans);
    if (!agreed) {
        return false;
    }

    const acceptResponse = await apiFetch('/marketplace/accept', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    const acceptData = await parseResponse(acceptResponse);
    if (!acceptResponse.ok) {
        throw new Error(acceptData.detail || 'Could not accept Marketplace image terms.');
    }

    log('Marketplace image terms accepted in the target subscription.', 'success');
    return true;
}

function showMarketplaceTermsDialog(plans) {
    return new Promise((resolve) => {
        const modal = document.getElementById('marketplace-terms-modal');
        const messageEl = document.getElementById('marketplace-terms-message');
        const listEl = document.getElementById('marketplace-terms-list');
        const cancelBtn = document.getElementById('marketplace-terms-cancel');
        const acceptBtn = document.getElementById('marketplace-terms-accept');

        if (!modal || !messageEl || !listEl || !cancelBtn || !acceptBtn) {
            log('Marketplace terms dialog is missing from the page. Refresh the browser and try again.', 'error');
            resolve(false);
            return;
        }

        messageEl.textContent =
            'One or more selected VMs use Azure Marketplace images. Accept the image terms in the target subscription before migration can continue.';
        listEl.innerHTML = '';
        plans.forEach((plan) => {
            const item = document.createElement('li');
            const title = document.createElement('strong');
            title.textContent = `${plan.publisher} / ${plan.product} / ${plan.name}`;
            item.appendChild(title);

            const vmNames = (plan.vms || []).join(', ');
            if (vmNames) {
                item.appendChild(document.createTextNode(` - VMs: ${vmNames}`));
            }

            const links = [
                ['Terms', plan.marketplace_terms_link],
                ['License', plan.license_text_link],
                ['Privacy', plan.privacy_policy_link]
            ].filter(([, href]) => href);

            if (links.length) {
                item.appendChild(document.createTextNode(' '));
                links.forEach(([label, href], index) => {
                    const link = document.createElement('a');
                    link.href = href;
                    link.target = '_blank';
                    link.rel = 'noopener noreferrer';
                    link.textContent = label;
                    item.appendChild(link);
                    if (index < links.length - 1) {
                        item.appendChild(document.createTextNode(' | '));
                    }
                });
            }

            if (plan.agreement_error) {
                const errorText = document.createElement('span');
                errorText.textContent = ` (${plan.agreement_error})`;
                errorText.className = 'log-error';
                item.appendChild(errorText);
            }

            listEl.appendChild(item);
        });

        const cleanup = () => {
            modal.classList.add('hidden');
            cancelBtn.removeEventListener('click', onCancel);
            acceptBtn.removeEventListener('click', onAccept);
        };
        const onCancel = () => { cleanup(); resolve(false); };
        const onAccept = () => { cleanup(); resolve(true); };

        cancelBtn.addEventListener('click', onCancel);
        acceptBtn.addEventListener('click', onAccept);
        modal.classList.remove('hidden');
    });
}

function showSnapshotCleanupDialog() {
    return new Promise((resolve) => {
        const modal = document.getElementById('snapshot-cleanup-modal');
        const cancelBtn = document.getElementById('snapshot-cleanup-cancel');
        const confirmBtn = document.getElementById('snapshot-cleanup-confirm');

        if (!modal || !cancelBtn || !confirmBtn) {
            log('Snapshot cleanup dialog is missing from the page. Refresh the browser and try again.', 'error');
            resolve(false);
            return;
        }

        const cleanup = () => {
            modal.classList.add('hidden');
            cancelBtn.removeEventListener('click', onCancel);
            confirmBtn.removeEventListener('click', onConfirm);
        };
        const onCancel = () => { cleanup(); resolve(false); };
        const onConfirm = () => { cleanup(); resolve(true); };

        cancelBtn.addEventListener('click', onCancel);
        confirmBtn.addEventListener('click', onConfirm);
        modal.classList.remove('hidden');
    });
}
