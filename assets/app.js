/**
 * LightByte — Frontend Controller (Vanilla ES6)
 *
 * Handles drag-and-drop & file selection, client-side validation, sequential
 * XMLHttpRequest uploads with real upload/processing progress, compression
 * preset/custom parameters, before/after image comparison modal, and batch ZIP
 * downloads.
 */

(() => {
    'use strict';

    const ALLOWED_EXTENSIONS = new Set(['jpg', 'jpeg', 'png', 'webp', 'pdf']);
    const ALLOWED_MIMES = new Set([
        'image/jpeg',
        'image/pjpeg',
        'image/png',
        'image/webp',
        'application/pdf',
        'application/x-pdf',
    ]);

    const IS_LOCALHOST = ['localhost', '127.0.0.1', '::1'].includes(window.location.hostname);

    const state = {
        status: window.__INITIAL_STATUS__ || null,
        mode: 'preset', // 'preset' | 'custom'
        items: [],      // { uid, file, thumbUrl, status, progress, phase, result, error }
        isProcessing: false,
        activeWorkers: 0,
        concurrencyLimit: Math.min(8, Math.max(4, navigator.hardwareConcurrency || 4)),
        activeServerUploads: 0,
        serverConcurrencyLimit: IS_LOCALHOST ? 6 : 2,
        serverSlotQueue: [],
    };

    // DOM References
    const el = {
        enginePill:          document.getElementById('enginePill'),
        capabilityNotices:   document.getElementById('capabilityNotices'),
        clientErrors:        document.getElementById('clientErrors'),
        dropZone:            document.getElementById('dropZone'),
        fileInput:           document.getElementById('fileInput'),
        browseBtn:           document.getElementById('browseBtn'),
        maxFileSizeLabel:    document.getElementById('maxFileSizeLabel'),
        actionBar:           document.getElementById('actionBar'),
        queueSummary:        document.getElementById('queueSummary'),
        savingsSummary:      document.getElementById('savingsSummary'),
        clearAllBtn:         document.getElementById('clearAllBtn'),
        downloadZipBtn:      document.getElementById('downloadZipBtn'),
        startCompressBtn:    document.getElementById('startCompressBtn'),
        resultsList:         document.getElementById('resultsList'),
        modeTabs:            document.querySelectorAll('.mode-tab'),
        presetsPanel:        document.getElementById('presetsPanel'),
        customPanel:         document.getElementById('customPanel'),
        qualitySlider:       document.getElementById('qualitySlider'),
        qualityValue:        document.getElementById('qualityValue'),
        pdfDpiSlider:        document.getElementById('pdfDpiSlider'),
        pdfDpiValue:         document.getElementById('pdfDpiValue'),
        maxWidthInput:       document.getElementById('maxWidthInput'),
        maxHeightInput:      document.getElementById('maxHeightInput'),
        targetSizeInput:     document.getElementById('targetSizeInput'),
        stripMetadataToggle: document.getElementById('stripMetadataToggle'),
        convertWebpToggle:   document.getElementById('convertWebpToggle'),
        autoCompressToggle:  document.getElementById('autoCompressToggle'),
        webpSwitchRow:       document.getElementById('webpSwitchRow'),
        webpSwitchHint:      document.getElementById('webpSwitchHint'),
        // Modal
        previewModal:        document.getElementById('previewModal'),
        previewTitle:        document.getElementById('previewTitle'),
        previewSubtitle:     document.getElementById('previewSubtitle'),
        compareStage:        document.getElementById('compareStage'),
        compareOriginalImg:  document.getElementById('compareOriginalImg'),
        compareCompressedImg:document.getElementById('compareCompressedImg'),
        compareOriginalWrap: document.getElementById('compareOriginalWrap'),
        compareDivider:      document.getElementById('compareDivider'),
        compareRange:        document.getElementById('compareRange'),
        previewStats:        document.getElementById('previewStats'),
        previewDownloadBtn:  document.getElementById('previewDownloadBtn'),
    };

    // -------------------------------------------------------------------------
    // Helpers
    // -------------------------------------------------------------------------

    function formatBytes(bytes) {
        if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
        const units = ['B', 'KB', 'MB', 'GB'];
        const p = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
        const val = bytes / (1024 ** p);
        const decimals = p === 0 ? 0 : val >= 100 ? 0 : val >= 10 ? 1 : 2;
        return `${val.toFixed(decimals)} ${units[p]}`;
    }

    function getFileExtension(name) {
        const dot = name.lastIndexOf('.');
        return dot >= 0 ? name.slice(dot + 1).toLowerCase() : '';
    }

    function createUid() {
        return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 9)}`;
    }

    function addNotice(container, message, type = 'warn', dismissible = true) {
        const box = document.createElement('div');
        box.className = `notice notice--${type}`;
        const span = document.createElement('span');
        span.textContent = message;
        box.appendChild(span);

        if (dismissible) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'notice-close';
            btn.setAttribute('aria-label', 'Dismiss notice');
            btn.innerHTML = '&times;';
            btn.addEventListener('click', () => box.remove());
            box.appendChild(btn);
        }
        container.appendChild(box);
    }

    // -------------------------------------------------------------------------
    // Server Capabilities Sync
    // -------------------------------------------------------------------------

    async function refreshServerStatus() {
        try {
            const res = await fetch('status.php', { cache: 'no-store' });
            if (res.ok) {
                const data = await res.json();
                if (data && data.ok) {
                    state.status = data;
                }
            }
        } catch {
            // Fall back to server-rendered initial status silently
        }
        applyStatusToUi();
    }

    function applyStatusToUi() {
        if (!state.status) return;
        const { engines, limits } = state.status;

        if (limits && limits.max_file_size_human) {
            el.maxFileSizeLabel.textContent = limits.max_file_size_human;
        }

        if (el.enginePill) {
            const imgOk = engines?.image?.available;
            const pdfOk = engines?.pdf?.available;
            const imgName = imgOk ? engines.image.engine.toUpperCase() : 'No Image Engine';
            const pdfName = pdfOk ? (engines.pdf.engine === 'ghostscript' ? 'Ghostscript' : 'Imagick PDF') : 'No PDF Engine';

            el.enginePill.textContent = `${imgName} · ${pdfName}`;
            el.enginePill.classList.remove('engine-pill--ready', 'engine-pill--partial');
            el.enginePill.classList.add(imgOk && pdfOk ? 'engine-pill--ready' : 'engine-pill--partial');
        }

        el.capabilityNotices.innerHTML = '';
        if (engines?.image?.notice) {
            addNotice(el.capabilityNotices, engines.image.notice, 'warn', false);
        }
        if (engines?.pdf?.notice) {
            addNotice(el.capabilityNotices, engines.pdf.notice, 'info', false);
        }
        if (engines && engines.fileinfo_available === false) {
            addNotice(el.capabilityNotices, 'PHP fileinfo extension is missing. Server-side MIME validation will reject uploads until enabled.', 'error', false);
        }

        if (engines?.image && !engines.image.webp_supported) {
            el.convertWebpToggle.checked = false;
            el.convertWebpToggle.disabled = true;
            el.webpSwitchRow.classList.add('is-disabled');
            el.webpSwitchHint.textContent = 'WebP encoding is not available on this server build.';
        }
    }

    // -------------------------------------------------------------------------
    // Controls & Modes
    // -------------------------------------------------------------------------

    el.modeTabs.forEach((tab) => {
        tab.addEventListener('click', () => {
            const selectedMode = tab.dataset.mode;
            state.mode = selectedMode;
            el.modeTabs.forEach((t) => {
                const active = t.dataset.mode === selectedMode;
                t.classList.toggle('is-active', active);
                t.setAttribute('aria-selected', active ? 'true' : 'false');
            });
            el.presetsPanel.hidden = selectedMode !== 'preset';
            el.customPanel.hidden = selectedMode !== 'custom';
        });
    });

    el.qualitySlider.addEventListener('input', () => {
        el.qualityValue.textContent = `${el.qualitySlider.value}%`;
    });

    el.pdfDpiSlider.addEventListener('input', () => {
        el.pdfDpiValue.textContent = `${el.pdfDpiSlider.value} DPI`;
    });

    // -------------------------------------------------------------------------
    // File Queueing & Client-Side Validation
    // -------------------------------------------------------------------------

    function handleIncomingFiles(fileList) {
        if (!fileList || fileList.length === 0) return;
        el.clientErrors.innerHTML = '';

        const maxBytes = state.status?.limits?.max_file_size_bytes || (200 * 1024 * 1024);
        const maxBatch = state.status?.limits?.max_batch_files || 50;

        for (const file of Array.from(fileList)) {
            if (state.items.length >= maxBatch) {
                addNotice(el.clientErrors, `Batch limit reached (${maxBatch} files max per queue).`, 'warn');
                break;
            }

            const ext = getFileExtension(file.name);
            const mimeOk = !file.type || ALLOWED_MIMES.has(file.type.toLowerCase());
            if (!ALLOWED_EXTENSIONS.has(ext) || !mimeOk) {
                addNotice(el.clientErrors, `"${file.name}" skipped — only JPG, PNG, WebP, and PDF files are supported.`, 'error');
                continue;
            }

            if (file.size <= 0) {
                addNotice(el.clientErrors, `"${file.name}" skipped — file is empty (0 bytes).`, 'error');
                continue;
            }

            if (file.size > maxBytes) {
                addNotice(
                    el.clientErrors,
                    `"${file.name}" (${formatBytes(file.size)}) exceeds the ${formatBytes(maxBytes)} upload limit.`,
                    'error'
                );
                continue;
            }

            const isImage = ext !== 'pdf';
            const thumbUrl = isImage ? URL.createObjectURL(file) : null;

            state.items.push({
                uid: createUid(),
                file,
                ext,
                isImage,
                thumbUrl,
                status: 'queued', // 'queued' | 'uploading' | 'processing' | 'done' | 'error'
                progress: 0,
                result: null,
                error: null,
            });
        }

        renderQueue();
        if (el.autoCompressToggle && el.autoCompressToggle.checked) {
            processQueuedFiles();
        }
    }

    el.browseBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        el.fileInput.click();
    });

    el.dropZone.addEventListener('click', () => el.fileInput.click());
    el.dropZone.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            el.fileInput.click();
        }
    });

    el.fileInput.addEventListener('change', () => {
        handleIncomingFiles(el.fileInput.files);
        el.fileInput.value = '';
    });

    ['dragenter', 'dragover'].forEach((evt) => {
        el.dropZone.addEventListener(evt, (e) => {
            e.preventDefault();
            e.stopPropagation();
            el.dropZone.classList.add('is-dragover');
        });
    });

    ['dragleave', 'drop'].forEach((evt) => {
        el.dropZone.addEventListener(evt, (e) => {
            e.preventDefault();
            e.stopPropagation();
            el.dropZone.classList.remove('is-dragover');
        });
    });

    function collectDroppedFiles(dataTransfer) {
        if (!dataTransfer) return Promise.resolve([]);

        // Snapshot DataTransfer items and fallback FileList synchronously before any await
        // (Chrome invalidates DataTransferItemList after the synchronous drop turn ends)
        const fallbackFiles = Array.from(dataTransfer.files || []);
        const items = dataTransfer.items ? Array.from(dataTransfer.items) : [];
        if (items.length === 0 || typeof items[0].webkitGetAsEntry !== 'function') {
            return Promise.resolve(fallbackFiles);
        }

        const snapshot = items.map((dtItem) => ({
            entry: dtItem.webkitGetAsEntry(),
            file: dtItem.getAsFile(),
        }));

        const hasDirectory = snapshot.some((s) => s.entry && s.entry.isDirectory);
        if (!hasDirectory) {
            return Promise.resolve(fallbackFiles.length > 0
                ? fallbackFiles
                : snapshot.map((s) => s.file).filter(Boolean));
        }

        const collected = [];
        const walkEntry = (entry) => new Promise((resolve) => {
            if (!entry) return resolve();
            if (entry.isFile) {
                entry.file((file) => {
                    collected.push(file);
                    resolve();
                }, () => resolve());
            } else if (entry.isDirectory) {
                const reader = entry.createReader();
                const readAll = () => {
                    reader.readEntries(async (entries) => {
                        if (!entries || entries.length === 0) {
                            resolve();
                            return;
                        }
                        for (const child of entries) {
                            await walkEntry(child);
                        }
                        readAll();
                    }, () => resolve());
                };
                readAll();
            } else {
                resolve();
            }
        });

        return (async () => {
            for (const item of snapshot) {
                if (item.entry) {
                    await walkEntry(item.entry);
                } else if (item.file) {
                    collected.push(item.file);
                }
            }
            return collected;
        })();
    }

    el.dropZone.addEventListener('drop', (e) => {
        const filesPromise = collectDroppedFiles(e.dataTransfer);
        filesPromise.then((files) => handleIncomingFiles(files));
    });

    // Paste images directly from clipboard (Ctrl+V)
    document.addEventListener('paste', (e) => {
        const dt = e.clipboardData;
        if (!dt || !dt.items) return;
        const pasted = [];
        for (const item of Array.from(dt.items)) {
            if (item.kind === 'file') {
                const f = item.getAsFile();
                if (f) {
                    const ext = getFileExtension(f.name) || (f.type.split('/')[1] || 'png').replace('jpeg', 'jpg');
                    const named = f.name && f.name !== 'image.png'
                        ? f
                        : new File([f], `pasted-${Date.now()}.${ext}`, { type: f.type });
                    pasted.push(named);
                }
            }
        }
        if (pasted.length > 0) {
            handleIncomingFiles(pasted);
        }
    });

    // -------------------------------------------------------------------------
    // Rendering Queue & Results
    // -------------------------------------------------------------------------

    function updateActionBar() {
        const totalFiles = state.items.length;
        el.actionBar.hidden = totalFiles === 0;

        if (totalFiles === 0) {
            return;
        }

        const totalOriginalBytes = state.items.reduce((sum, item) => sum + item.file.size, 0);
        el.queueSummary.textContent = `${totalFiles} ${totalFiles === 1 ? 'file' : 'files'} · ${formatBytes(totalOriginalBytes)}`;

        const completedItems = state.items.filter((i) => i.status === 'done' && i.result);
        const queuedCount = state.items.filter((i) => i.status === 'queued').length;

        if (completedItems.length > 0) {
            const origDone = completedItems.reduce((s, i) => s + i.result.original_size, 0);
            const compDone = completedItems.reduce((s, i) => s + i.result.compressed_size, 0);
            const saved = Math.max(0, origDone - compDone);
            const pct = origDone > 0 ? ((saved / origDone) * 100).toFixed(1) : '0.0';
            el.savingsSummary.textContent = `Saved ${formatBytes(saved)} (-${pct}%)`;
            el.savingsSummary.hidden = false;
        } else {
            el.savingsSummary.hidden = true;
        }

        el.downloadZipBtn.hidden = completedItems.length < 1;

        el.startCompressBtn.disabled = state.isProcessing || (queuedCount === 0 && completedItems.length === 0);
        el.startCompressBtn.textContent = state.isProcessing
            ? 'Compressing…'
            : queuedCount > 0
                ? `Compress ${queuedCount} ${queuedCount === 1 ? 'File' : 'Files'}`
                : 'Re-compress All';

        el.clearAllBtn.disabled = state.isProcessing;
    }

    function renderQueue() {
        updateActionBar();
        if (state.items.length === 0) {
            el.resultsList.innerHTML = '';
            return;
        }

        el.resultsList.innerHTML = '';
        for (const item of state.items) {
            el.resultsList.appendChild(buildFileCard(item));
        }
    }

    function refreshSingleCard(item) {
        updateActionBar();
        const existing = el.resultsList.querySelector(`[data-uid="${item.uid}"]`);
        const fresh = buildFileCard(item);
        if (existing) {
            existing.replaceWith(fresh);
        } else {
            el.resultsList.appendChild(fresh);
        }
    }

    function buildFileCard(item) {
        const card = document.createElement('article');
        card.className = 'file-card';
        card.dataset.uid = item.uid;

        // Thumbnail / format icon
        const thumb = document.createElement('div');
        thumb.className = `file-thumb${item.isImage ? '' : ' file-thumb--pdf'}`;
        if (item.isImage && item.thumbUrl) {
            const img = document.createElement('img');
            img.src = item.thumbUrl;
            img.alt = '';
            thumb.appendChild(img);
        } else {
            thumb.textContent = item.ext.toUpperCase();
        }
        card.appendChild(thumb);

        // Info column
        const info = document.createElement('div');
        info.className = 'file-info';

        const titleRow = document.createElement('div');
        titleRow.className = 'file-title-row';
        const nameEl = document.createElement('span');
        nameEl.className = 'file-name';
        nameEl.textContent = item.file.name;
        nameEl.title = item.file.name;
        titleRow.appendChild(nameEl);

        if (item.status === 'done' && item.result) {
            const badge = document.createElement('span');
            if (item.result.kept_original) {
                badge.className = 'file-badge file-badge--kept';
                badge.textContent = 'Original kept';
            } else {
                badge.className = 'file-badge file-badge--saved';
                badge.textContent = `-${item.result.saved_percent}%`;
            }
            titleRow.appendChild(badge);
        } else if (item.status === 'error') {
            const badge = document.createElement('span');
            badge.className = 'file-badge file-badge--error';
            badge.textContent = 'Failed';
            titleRow.appendChild(badge);
        } else {
            const badge = document.createElement('span');
            badge.className = 'file-badge';
            badge.textContent = item.status === 'queued'
                ? 'Ready'
                : item.status === 'uploading'
                    ? `Uploading ${item.progress}%`
                    : 'Compressing…';
            titleRow.appendChild(badge);
        }

        info.appendChild(titleRow);

        const meta = document.createElement('div');
        meta.className = 'file-meta';
        if (item.status === 'done' && item.result) {
            const r = item.result;
            const summary = document.createElement('span');
            summary.innerHTML = `${r.original_size_human} &rarr; <strong>${r.compressed_size_human}</strong>`;
            meta.appendChild(summary);

            const fmt = document.createElement('span');
            fmt.textContent = r.output_format;
            meta.appendChild(fmt);

            if (r.dimensions) {
                const dim = document.createElement('span');
                dim.textContent = `${r.dimensions.width}×${r.dimensions.height}px`;
                meta.appendChild(dim);
            }

            if (Number.isFinite(r.elapsed_ms)) {
                const timing = document.createElement('span');
                timing.textContent = r.elapsed_ms < 1000 ? `${r.elapsed_ms} ms` : `${(r.elapsed_ms / 1000).toFixed(2)} s`;
                meta.appendChild(timing);
            }
        } else {
            const sizeSpan = document.createElement('span');
            sizeSpan.textContent = `${formatBytes(item.file.size)} · ${item.ext.toUpperCase()}`;
            meta.appendChild(sizeSpan);
        }
        info.appendChild(meta);

        if (item.status === 'uploading' || item.status === 'processing') {
            const track = document.createElement('div');
            track.className = 'progress-track';
            const fill = document.createElement('div');
            fill.className = `progress-fill${item.status === 'processing' ? ' is-processing' : ''}`;
            fill.style.width = item.status === 'processing' ? '100%' : `${item.progress}%`;
            track.appendChild(fill);
            info.appendChild(track);
        }

        if (item.result?.note) {
            const note = document.createElement('div');
            note.className = 'file-note';
            note.textContent = item.result.note;
            info.appendChild(note);
        }

        if (item.error) {
            const err = document.createElement('div');
            err.className = 'file-error';
            err.textContent = item.error;
            info.appendChild(err);
        }

        card.appendChild(info);

        // Actions column
        const actions = document.createElement('div');
        actions.className = 'file-actions';

        if (item.status === 'done' && item.result) {
            if (item.result.category === 'image' && item.result.blobUrl) {
                const previewBtn = document.createElement('button');
                previewBtn.type = 'button';
                previewBtn.className = 'btn btn-secondary btn-sm';
                previewBtn.textContent = 'Preview';
                previewBtn.addEventListener('click', () => openPreviewModal(item));
                actions.appendChild(previewBtn);
            }

            const dlLink = document.createElement('a');
            dlLink.className = 'btn btn-primary btn-sm';
            dlLink.href = item.result.blobUrl;
            dlLink.setAttribute('download', item.result.download_name);
            dlLink.textContent = 'Download';
            actions.appendChild(dlLink);
        } else if (item.status === 'uploading') {
            const cancelBtn = document.createElement('button');
            cancelBtn.type = 'button';
            cancelBtn.className = 'btn btn-ghost btn-sm';
            cancelBtn.textContent = 'Cancel';
            cancelBtn.addEventListener('click', () => {
                if (typeof item.cancelUpload === 'function') {
                    item.cancelUpload();
                }
            });
            actions.appendChild(cancelBtn);
        } else if (item.status === 'queued' || item.status === 'error') {
            if (item.status === 'error') {
                const retryBtn = document.createElement('button');
                retryBtn.type = 'button';
                retryBtn.className = 'btn btn-secondary btn-sm';
                retryBtn.textContent = 'Retry';
                retryBtn.disabled = state.isProcessing;
                retryBtn.addEventListener('click', () => {
                    item.status = 'queued';
                    item.error = null;
                    item.progress = 0;
                    refreshSingleCard(item);
                    processQueuedFiles();
                });
                actions.appendChild(retryBtn);
            }

            const removeBtn = document.createElement('button');
            removeBtn.type = 'button';
            removeBtn.className = 'btn btn-ghost btn-sm';
            removeBtn.textContent = 'Remove';
            removeBtn.disabled = state.isProcessing;
            removeBtn.addEventListener('click', () => {
                if (item.thumbUrl) URL.revokeObjectURL(item.thumbUrl);
                if (item.result?.blobUrl && item.result.blobUrl !== item.thumbUrl) {
                    URL.revokeObjectURL(item.result.blobUrl);
                }
                state.items = state.items.filter((i) => i.uid !== item.uid);
                renderQueue();
            });
            actions.appendChild(removeBtn);
        }

        card.appendChild(actions);
        return card;
    }

    // -------------------------------------------------------------------------
    // Compression Execution via XMLHttpRequest
    // -------------------------------------------------------------------------

    function collectCompressionOptions() {
        const presetInput = document.querySelector('input[name="preset"]:checked');
        return {
            mode: state.mode,
            preset: presetInput ? presetInput.value : 'balanced',
            quality: el.qualitySlider.value,
            pdf_dpi: el.pdfDpiSlider.value,
            max_width: el.maxWidthInput.value.trim(),
            max_height: el.maxHeightInput.value.trim(),
            target_size_kb: el.targetSizeInput.value.trim(),
            strip_metadata: el.stripMetadataToggle.checked ? '1' : '0',
            convert_to_webp: el.convertWebpToggle.checked ? '1' : '0',
        };
    }

    function decodeMetaHeader(b64Header) {
        if (!b64Header) return null;
        try {
            const binary = atob(b64Header);
            const bytes = new Uint8Array(binary.length);
            for (let i = 0; i < binary.length; i++) {
                bytes[i] = binary.charCodeAt(i);
            }
            return JSON.parse(new TextDecoder('utf-8').decode(bytes));
        } catch {
            return null;
        }
    }

    function randomHexToken() {
        const buf = new Uint8Array(16);
        crypto.getRandomValues(buf);
        return Array.from(buf, (b) => b.toString(16).padStart(2, '0')).join('');
    }

    function sendXhr(formData, responseType, onProgress, registerAbort) {
        return new Promise((resolve, reject) => {
            const xhr = new XMLHttpRequest();
            xhr.responseType = responseType;
            if (registerAbort) registerAbort(() => xhr.abort());

            xhr.upload.addEventListener('progress', (e) => {
                if (e.lengthComputable && onProgress) {
                    onProgress(e.loaded / e.total);
                }
            });

            xhr.addEventListener('load', () => resolve(xhr));
            xhr.addEventListener('error', () => reject(new Error('Network error occurred while uploading file.')));
            xhr.addEventListener('abort', () => reject(new Error('Upload cancelled.')));

            xhr.open('POST', 'compress.php', true);
            xhr.send(formData);
        });
    }

    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

    async function sendXhrWithRetry(buildFormData, responseType, onProgress, registerAbort, isCancelled) {
        const retryStatuses = new Set([409, 429, 503]);
        const maxAttempts = 3;

        for (let attempt = 0; attempt < maxAttempts; attempt++) {
            if (isCancelled && isCancelled()) {
                throw new Error('Upload cancelled.');
            }

            const xhr = await sendXhr(buildFormData(), responseType, onProgress, registerAbort);
            if (!retryStatuses.has(xhr.status) || attempt === maxAttempts - 1) {
                return xhr;
            }

            // If a shared-hosting WAF / rate-limiter returns 409/429/503, throttle concurrency down to 1 and back off
            state.concurrencyLimit = 1;
            await sleep(1000 * (attempt + 1));
        }

        throw new Error('Server rate limit reached. Please retry.');
    }

    async function extractErrorMessage(xhr) {
        let errorMsg = `Server returned status ${xhr.status}.`;
        try {
            const rawText = xhr.response instanceof Blob
                ? await xhr.response.text()
                : (typeof xhr.responseText === 'string' ? xhr.responseText : '');
            if (!rawText) return errorMsg;

            try {
                const errJson = JSON.parse(rawText);
                if (errJson?.error) return errJson.error;
            } catch {
                if (xhr.status === 504) {
                    return 'Server timed out (504). Try a smaller file or wait a few seconds and retry.';
                }
                if (xhr.status === 502 || xhr.status === 503) {
                    return `Server temporarily unavailable (${xhr.status}). Please retry in a moment.`;
                }
                // Non-JSON HTML/text response (e.g. host WAF / rate-limiter)
                const clean = rawText.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim();
                if (clean) {
                    return `Server returned ${xhr.status}: ${clean.slice(0, 140)}`;
                }
            }
        } catch {
            // Keep default status message
        }
        return errorMsg;
    }

    function computeClientTargetDimensions(origW, origH, maxW, maxH) {
        if (!maxW && !maxH) return [origW, origH];
        const scaleW = maxW && origW > maxW ? (maxW / origW) : 1.0;
        const scaleH = maxH && origH > maxH ? (maxH / origH) : 1.0;
        const scale = Math.min(scaleW, scaleH);
        if (scale >= 1.0) return [origW, origH];
        return [Math.max(1, Math.round(origW * scale)), Math.max(1, Math.round(origH * scale))];
    }

    async function canvasToBlob(canvas, mime, qualityRatio) {
        if (typeof canvas.convertToBlob === 'function') {
            return canvas.convertToBlob({ type: mime, quality: qualityRatio });
        }
        return new Promise((resolve) => {
            canvas.toBlob((blob) => resolve(blob), mime, qualityRatio);
        });
    }

    async function tryCompressImageInBrowser(item, options) {
        if (!item.isImage || typeof createImageBitmap !== 'function') return null;
        if (options.strip_metadata !== '1') return null;

        const convertWebp = options.convert_to_webp === '1';
        const isJpg = item.ext === 'jpg' || item.ext === 'jpeg';
        const isWebp = item.ext === 'webp';
        if (!convertWebp && !isJpg && !isWebp) return null;

        const targetExt = convertWebp ? 'webp' : (isWebp ? 'webp' : 'jpg');
        const targetMime = targetExt === 'webp' ? 'image/webp' : 'image/jpeg';

        const presetQualities = { low: 80, balanced: 68, maximum: 45 };
        let quality = options.mode === 'custom' && options.quality
            ? parseInt(options.quality, 10)
            : (presetQualities[options.preset] ?? 75);
        quality = Math.max(10, Math.min(95, Number.isFinite(quality) ? quality : 75));

        const maxW = options.mode === 'custom' && options.max_width ? parseInt(options.max_width, 10) : null;
        const maxH = options.mode === 'custom' && options.max_height ? parseInt(options.max_height, 10) : null;
        const targetKb = options.mode === 'custom' && options.target_size_kb ? parseInt(options.target_size_kb, 10) : null;

        const t0 = performance.now();
        let bitmap = null;
        try {
            bitmap = await createImageBitmap(item.file);
            const origW = bitmap.width;
            const origH = bitmap.height;
            const [newW, newH] = computeClientTargetDimensions(origW, origH, maxW, maxH);

            let canvas;
            if (typeof OffscreenCanvas !== 'undefined' && typeof OffscreenCanvas.prototype.convertToBlob === 'function') {
                canvas = new OffscreenCanvas(newW, newH);
            } else {
                canvas = document.createElement('canvas');
                canvas.width = newW;
                canvas.height = newH;
            }
            const ctx = canvas.getContext('2d');
            if (!ctx) return null;

            if (targetMime === 'image/jpeg') {
                ctx.fillStyle = '#ffffff';
                ctx.fillRect(0, 0, newW, newH);
            }
            ctx.imageSmoothingEnabled = true;
            ctx.imageSmoothingQuality = 'high';
            ctx.drawImage(bitmap, 0, 0, newW, newH);

            let bestBlob = null;
            let note = null;

            if (targetKb && targetKb > 0) {
                const targetBytes = targetKb * 1024;
                let low = 10;
                let high = quality;
                let foundUnder = false;
                for (let i = 0; i < 5 && low <= high; i++) {
                    const mid = Math.floor((low + high) / 2);
                    const probe = await canvasToBlob(canvas, targetMime, mid / 100);
                    if (!probe || probe.type !== targetMime) return null;
                    if (probe.size <= targetBytes) {
                        foundUnder = true;
                        bestBlob = probe;
                        low = mid + 1;
                    } else {
                        if (!foundUnder && (!bestBlob || probe.size < bestBlob.size)) {
                            bestBlob = probe;
                        }
                        high = mid - 1;
                    }
                }
                if (!foundUnder) {
                    // Let server handle dimension step-down if needed
                    return null;
                }
            } else {
                const calibratedQ = targetMime === 'image/jpeg'
                    ? Math.max(0.10, (quality - 4) / 100)
                    : quality / 100;
                bestBlob = await canvasToBlob(canvas, targetMime, calibratedQ);
            }

            if (!bestBlob || bestBlob.type !== targetMime || bestBlob.size <= 0) {
                return null;
            }

            // If browser encode saved < 8% (e.g. non-optimized Huffman tables), let server Pillow try
            const minBrowserGainRatio = convertWebp ? 1.0 : 0.92;
            if (bestBlob.size >= item.file.size * minBrowserGainRatio) {
                return null;
            }

            const dot = item.file.name.lastIndexOf('.');
            const stem = (dot > 0 ? item.file.name.slice(0, dot) : item.file.name).replace(/[\x00-\x1f\x7f"<>:|?*\\/]+/g, '-').slice(0, 120) || 'compressed-file';
            const downloadName = `${stem}.${targetExt}`;
            const origSize = item.file.size;
            const compSize = bestBlob.size;
            const savedBytes = Math.max(0, origSize - compSize);
            const savedPct = origSize > 0 ? Number(((savedBytes / origSize) * 100).toFixed(1)) : 0;

            return {
                ok: true,
                original_name: item.file.name,
                download_name: downloadName,
                category: 'image',
                source_format: item.ext.toUpperCase(),
                output_format: targetExt.toUpperCase(),
                output_mime: targetMime,
                original_size: origSize,
                compressed_size: compSize,
                original_size_human: formatBytes(origSize),
                compressed_size_human: formatBytes(compSize),
                saved_bytes: savedBytes,
                saved_bytes_human: formatBytes(savedBytes),
                saved_percent: savedPct,
                kept_original: false,
                engine: 'browser-fast',
                elapsed_ms: Math.max(1, Math.round(performance.now() - t0)),
                note,
                dimensions: {
                    original_width: origW,
                    original_height: origH,
                    width: newW,
                    height: newH,
                },
                blob: bestBlob,
                blobUrl: URL.createObjectURL(bestBlob),
            };
        } catch {
            return null;
        } finally {
            if (bitmap && typeof bitmap.close === 'function') {
                bitmap.close();
            }
        }
    }

    function acquireServerSlot() {
        if (state.activeServerUploads < state.serverConcurrencyLimit) {
            state.activeServerUploads++;
            return Promise.resolve();
        }
        return new Promise((resolve) => {
            state.serverSlotQueue.push(resolve);
        });
    }

    function releaseServerSlot() {
        const nextResolve = state.serverSlotQueue.shift();
        if (nextResolve) {
            nextResolve();
        } else {
            state.activeServerUploads = Math.max(0, state.activeServerUploads - 1);
        }
    }

    async function uploadAndCompressItem(item, options) {
        const localPayload = await tryCompressImageInBrowser(item, options);
        if (localPayload) {
            item.status = 'done';
            item.progress = 100;
            item.result = localPayload;
            item.error = null;
            refreshSingleCard(item);
            return;
        }

        await acquireServerSlot();
        try {
            const chunkBytes = state.status?.limits?.chunk_size_bytes || (8 * 1024 * 1024);
            const singleCap  = state.status?.limits?.single_request_max_bytes || (60 * 1024 * 1024);
            const useChunks  = item.file.size > Math.min(chunkBytes, Math.floor(singleCap * 0.8));

            let cancelled = false;
            let abortActive = null;
            let activeUploadId = null;

            item.cancelUpload = () => {
                cancelled = true;
                if (abortActive) abortActive();
            };

            item.status = 'uploading';
            item.progress = 0;
            item.error = null;
            refreshSingleCard(item);

            try {
                let finalXhr;

                if (!useChunks) {
                    const buildForm = () => {
                        const formData = new FormData();
                        formData.append('file', item.file, item.file.name);
                        formData.append('response_mode', 'binary');
                        for (const [key, val] of Object.entries(options)) {
                            if (val !== '') formData.append(key, val);
                        }
                        return formData;
                    };

                    finalXhr = await sendXhrWithRetry(
                        buildForm,
                        'blob',
                        (ratio) => {
                            const pct = Math.min(99, Math.round(ratio * 100));
                            item.progress = pct;
                            if (pct >= 99) item.status = 'processing';
                            updateCardProgress(item);
                        },
                        (fn) => { abortActive = fn; },
                        () => cancelled
                    );
                } else {
                    activeUploadId = randomHexToken();
                    const totalChunks = Math.ceil(item.file.size / chunkBytes);

                    for (let idx = 0; idx < totalChunks; idx++) {
                        if (cancelled) throw new Error('Upload cancelled.');
                        const start = idx * chunkBytes;
                        const end = Math.min(item.file.size, start + chunkBytes);
                        const slice = item.file.slice(start, end);
                        const isLast = idx === totalChunks - 1;

                        const buildChunkForm = () => {
                            const formData = new FormData();
                            formData.append('file', slice, item.file.name);
                            formData.append('upload_id', activeUploadId);
                            formData.append('chunk_index', String(idx));
                            formData.append('total_chunks', String(totalChunks));
                            formData.append('original_name', item.file.name);

                            if (isLast) {
                                formData.append('response_mode', 'binary');
                                for (const [key, val] of Object.entries(options)) {
                                    if (val !== '') formData.append(key, val);
                                }
                            }
                            return formData;
                        };

                        const xhr = await sendXhrWithRetry(
                            buildChunkForm,
                            isLast ? 'blob' : 'text',
                            (ratio) => {
                                const overall = (idx + ratio) / totalChunks;
                                const pct = Math.min(99, Math.round(overall * 100));
                                item.progress = pct;
                                if (isLast && ratio >= 0.99) {
                                    item.status = 'processing';
                                }
                                updateCardProgress(item);
                            },
                            (fn) => { abortActive = fn; },
                            () => cancelled
                        );

                        if (!isLast) {
                            let ack = null;
                            try { ack = JSON.parse(xhr.responseText); } catch { ack = null; }
                            if (xhr.status < 200 || xhr.status >= 300 || !ack?.ok) {
                                const msg = ack?.error || await extractErrorMessage(xhr);
                                throw new Error(msg);
                            }
                        } else {
                            finalXhr = xhr;
                        }
                    }
                }

                item.status = 'processing';
                item.progress = 100;
                updateCardProgress(item);

                const metaHeader = finalXhr.getResponseHeader('X-Compress-Meta');
                const payload = decodeMetaHeader(metaHeader);

                if (finalXhr.status >= 200 && finalXhr.status < 300 && payload && payload.ok) {
                    const blob = payload.kept_original
                        ? item.file
                        : (finalXhr.response instanceof Blob ? finalXhr.response : null);

                    if (!blob) {
                        throw new Error('Server returned an empty compressed payload.');
                    }

                    payload.blob = blob;
                    payload.blobUrl = URL.createObjectURL(blob);
                    item.status = 'done';
                    item.result = payload;
                } else {
                    throw new Error(await extractErrorMessage(finalXhr));
                }
            } catch (err) {
                item.status = 'error';
                item.error = err?.message || 'Upload failed.';
                if (activeUploadId && cancelled) {
                    const cleanup = new FormData();
                    cleanup.append('action', 'abort_chunk');
                    cleanup.append('upload_id', activeUploadId);
                    navigator.sendBeacon?.('compress.php', cleanup);
                }
            } finally {
                item.cancelUpload = null;
                refreshSingleCard(item);
            }
        } finally {
            releaseServerSlot();
        }
    }

    function updateCardProgress(item) {
        const card = el.resultsList.querySelector(`[data-uid="${item.uid}"]`);
        if (!card) return;
        const badge = card.querySelector('.file-badge');
        const fill = card.querySelector('.progress-fill');
        if (badge) {
            badge.textContent = item.status === 'processing' ? 'Compressing…' : `Uploading ${item.progress}%`;
        }
        if (fill) {
            if (item.status === 'processing') {
                fill.classList.add('is-processing');
                fill.style.width = '100%';
            } else {
                fill.style.width = `${item.progress}%`;
            }
        }
    }

    async function processQueuedFiles() {
        const queuedCount = state.items.filter((i) => i.status === 'queued').length;
        if (queuedCount === 0) return;

        const maxConcurrency = Math.max(1, state.concurrencyLimit);
        const neededWorkers = Math.min(maxConcurrency - state.activeWorkers, queuedCount);
        if (neededWorkers <= 0) return;

        state.isProcessing = true;
        updateActionBar();

        const options = collectCompressionOptions();

        const worker = async () => {
            state.activeWorkers++;
            try {
                while (true) {
                    const next = state.items.find((i) => i.status === 'queued');
                    if (!next) break;
                    next.status = 'processing';
                    await uploadAndCompressItem(next, options);
                }
            } finally {
                state.activeWorkers--;
                if (state.activeWorkers === 0) {
                    state.isProcessing = false;
                    updateActionBar();
                }
            }
        };

        await Promise.all(Array.from({ length: neededWorkers }, () => worker()));
    }

    el.startCompressBtn.addEventListener('click', () => {
        if (state.isProcessing) return;
        const hasQueued = state.items.some((i) => i.status === 'queued');
        if (!hasQueued) {
            // Re-compress all completed/errored items with updated settings
            for (const item of state.items) {
                if (item.result?.blobUrl && item.result.blobUrl !== item.thumbUrl) {
                    URL.revokeObjectURL(item.result.blobUrl);
                }
                item.status = 'queued';
                item.progress = 0;
                item.result = null;
                item.error = null;
            }
            renderQueue();
        }
        processQueuedFiles();
    });

    el.clearAllBtn.addEventListener('click', () => {
        if (state.isProcessing) return;
        for (const item of state.items) {
            if (item.thumbUrl) URL.revokeObjectURL(item.thumbUrl);
            if (item.result?.blobUrl && item.result.blobUrl !== item.thumbUrl) {
                URL.revokeObjectURL(item.result.blobUrl);
            }
        }
        state.items = [];
        el.clientErrors.innerHTML = '';
        renderQueue();
    });

    // -------------------------------------------------------------------------
    // Client-Side Batch ZIP Download (Zero Server Storage)
    // -------------------------------------------------------------------------

    const CRC32_TABLE = (() => {
        const table = new Uint32Array(256);
        for (let i = 0; i < 256; i++) {
            let c = i;
            for (let k = 0; k < 8; k++) {
                c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
            }
            table[i] = c >>> 0;
        }
        return table;
    })();

    function crc32(bytes) {
        let crc = 0xffffffff;
        for (let i = 0; i < bytes.length; i++) {
            crc = CRC32_TABLE[(crc ^ bytes[i]) & 0xff] ^ (crc >>> 8);
        }
        return (crc ^ 0xffffffff) >>> 0;
    }

    async function buildZipBlob(entries) {
        const encoder = new TextEncoder();
        const localParts = [];
        const centralParts = [];
        let offset = 0;

        for (const entry of entries) {
            const nameBytes = encoder.encode(entry.name);
            const data = new Uint8Array(await entry.blob.arrayBuffer());
            const sum = crc32(data);

            const local = new DataView(new ArrayBuffer(30));
            local.setUint32(0, 0x04034b50, true);
            local.setUint16(4, 20, true);
            local.setUint16(6, 0x0800, true); // UTF-8 filename flag
            local.setUint16(8, 0, true);      // STORE (already compressed media)
            local.setUint16(10, 0, true);
            local.setUint16(12, 0, true);
            local.setUint32(14, sum, true);
            local.setUint32(18, data.length, true);
            local.setUint32(22, data.length, true);
            local.setUint16(26, nameBytes.length, true);
            local.setUint16(28, 0, true);

            localParts.push(local.buffer, nameBytes, data);

            const central = new DataView(new ArrayBuffer(46));
            central.setUint32(0, 0x02014b50, true);
            central.setUint16(4, 20, true);
            central.setUint16(6, 20, true);
            central.setUint16(8, 0x0800, true);
            central.setUint16(10, 0, true);
            central.setUint16(12, 0, true);
            central.setUint16(14, 0, true);
            central.setUint32(16, sum, true);
            central.setUint32(20, data.length, true);
            central.setUint32(24, data.length, true);
            central.setUint16(28, nameBytes.length, true);
            central.setUint16(30, 0, true);
            central.setUint16(32, 0, true);
            central.setUint16(34, 0, true);
            central.setUint16(36, 0, true);
            central.setUint32(38, 0, true);
            central.setUint32(42, offset, true);

            centralParts.push(central.buffer, nameBytes);
            offset += 30 + nameBytes.length + data.length;
        }

        const centralSize = centralParts.reduce((s, p) => s + p.byteLength, 0);
        const eocd = new DataView(new ArrayBuffer(22));
        eocd.setUint32(0, 0x06054b50, true);
        eocd.setUint16(4, 0, true);
        eocd.setUint16(6, 0, true);
        eocd.setUint16(8, entries.length, true);
        eocd.setUint16(10, entries.length, true);
        eocd.setUint32(12, centralSize, true);
        eocd.setUint32(16, offset, true);
        eocd.setUint16(20, 0, true);

        return new Blob([...localParts, ...centralParts, eocd.buffer], { type: 'application/zip' });
    }

    el.downloadZipBtn.addEventListener('click', async () => {
        const doneItems = state.items.filter((i) => i.status === 'done' && i.result?.blob);
        if (doneItems.length === 0) return;

        el.downloadZipBtn.disabled = true;
        try {
            const used = new Set();
            const entries = doneItems.map((item) => {
                let name = item.result.download_name;
                if (used.has(name.toLowerCase())) {
                    const dot = name.lastIndexOf('.');
                    const stem = dot >= 0 ? name.slice(0, dot) : name;
                    const ext = dot >= 0 ? name.slice(dot) : '';
                    let n = 2;
                    while (used.has(`${stem} (${n})${ext}`.toLowerCase())) n++;
                    name = `${stem} (${n})${ext}`;
                }
                used.add(name.toLowerCase());
                return { name, blob: item.result.blob };
            });

            const zipBlob = await buildZipBlob(entries);
            const url = URL.createObjectURL(zipBlob);
            const a = document.createElement('a');
            a.href = url;
            a.download = `compressed-files-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.zip`;
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(() => URL.revokeObjectURL(url), 5000);
        } finally {
            el.downloadZipBtn.disabled = false;
        }
    });

    // -------------------------------------------------------------------------
    // Before / After Image Preview Modal
    // -------------------------------------------------------------------------

    function setComparePosition(percent) {
        const clamped = Math.max(0, Math.min(100, Number(percent)));
        el.compareOriginalWrap.style.width = `${clamped}%`;
        el.compareDivider.style.left = `${clamped}%`;
        el.compareRange.value = String(clamped);
    }

    function openPreviewModal(item) {
        const result = item.result;
        el.previewTitle.textContent = result.original_name;
        const dimText = result.dimensions
            ? `${result.dimensions.original_width}×${result.dimensions.original_height} → ${result.dimensions.width}×${result.dimensions.height} px`
            : '';
        el.previewSubtitle.textContent = dimText;

        el.compareOriginalImg.src = item.thumbUrl;
        el.compareCompressedImg.src = result.blobUrl;

        // Match overlay image displayed width to base image width once loaded
        const syncOverlayImageWidth = () => {
            const w = el.compareCompressedImg.getBoundingClientRect().width;
            if (w > 0) {
                el.compareOriginalImg.style.width = `${w}px`;
            }
        };
        el.compareCompressedImg.onload = syncOverlayImageWidth;
        window.addEventListener('resize', syncOverlayImageWidth);

        el.previewStats.innerHTML = result.kept_original
            ? `${result.original_size_human} &middot; <strong>Original kept (already optimal)</strong>`
            : `${result.original_size_human} &rarr; <strong>${result.compressed_size_human}</strong> &middot; <span style="color: var(--success)">-${result.saved_percent}% saved</span>`;

        el.previewDownloadBtn.href = result.blobUrl;
        el.previewDownloadBtn.setAttribute('download', result.download_name);

        setComparePosition(50);
        el.previewModal.hidden = false;
        document.body.style.overflow = 'hidden';
        setTimeout(syncOverlayImageWidth, 30);
    }

    function closePreviewModal() {
        el.previewModal.hidden = true;
        document.body.style.overflow = '';
        el.compareOriginalImg.src = '';
        el.compareCompressedImg.src = '';
    }

    el.compareRange.addEventListener('input', (e) => {
        setComparePosition(e.target.value);
    });

    document.querySelectorAll('[data-close-modal]').forEach((node) => {
        node.addEventListener('click', closePreviewModal);
    });

    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && !el.previewModal.hidden) {
            closePreviewModal();
        }
    });

    // Boot (use server-preloaded capabilities; only fetch if absent)
    if (state.status) {
        applyStatusToUi();
    } else {
        refreshServerStatus();
    }
})();
