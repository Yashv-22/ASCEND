document.addEventListener("click", async (event) => {
  if (event.target.closest("[data-print]")) {
    window.print();
    return;
  }
  const button = event.target.closest("[data-copy-target]");
  if (!button) return;
  const target = document.getElementById(button.dataset.copyTarget);
  const status = document.getElementById(button.dataset.copyStatus || "");
  if (!target) return;
  try {
    await navigator.clipboard.writeText(target.value || target.textContent || "");
    if (status) status.textContent = "Copied locally. This did not send a message.";
  } catch (_error) {
    target.focus();
    target.select?.();
    if (status) status.textContent = "Clipboard access was blocked. Select the text and copy it manually.";
  }
});

(() => {
  const form = document.querySelector("form[data-intake-autosave]");
  if (!form) return;

  const status = form.querySelector("[data-draft-status]");
  const recovery = form.querySelector("[data-draft-recovery]");
  const restoreButton = form.querySelector("[data-restore-local]");
  const discardButton = form.querySelector("[data-discard-local]");
  const continueButton = form.querySelector("[data-continue-current]");
  const serverCopy = form.querySelector("[data-server-copy]");
  const serverCopyContent = form.querySelector("[data-server-copy-content]");
  const conflictCopyContent = document.querySelector("[data-conflict-copy-content]");
  const prefix = `ascend:intake:${form.dataset.ownerId}:${form.dataset.opportunityId}:`;
  const sessionKey = `${prefix}tab-id`;
  let tabId;
  try {
    tabId = sessionStorage.getItem(sessionKey);
    if (!tabId) {
      tabId = window.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
      sessionStorage.setItem(sessionKey, tabId);
    }
  } catch (_error) {
    tabId = window.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  }
  const key = `${prefix}${tabId}`;
  const getFields = () => Object.fromEntries(Array.from(form.elements)
    .filter((field) => field.name && !["csrfmiddlewaretoken", "base_updated_at", "conflict_resolution_token"].includes(field.name)
      && !["submit", "button"].includes(field.type))
    .map((field) => [field.name, field.type === "checkbox" ? String(field.checked) : field.value]));
  const setFields = (fields) => {
    for (const field of form.elements) {
      if (!field.name || !(field.name in fields)) continue;
      if (field.type === "checkbox") field.checked = fields[field.name] === "true";
      else field.value = fields[field.name];
    }
  };
  const sameFields = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const baseField = form.elements.namedItem("base_updated_at");
  let timer;
  let storageAvailable = true;
  let state = "clean";
  let dirty = false;
  let explicitRestore = false;
  let unresolvedOtherTab = false;
  let discarding = false;
  let selectedDraft = null;
  const serverFields = getFields();
  const originalBaseUpdatedAt = baseField?.value || "";
  const conflictSnapshot = document.getElementById("intake-conflict-snapshot");
  const conflictPage = Boolean(conflictSnapshot);
  const hasServerVersion = form.dataset.serverSaved === "true";

  const setState = (nextState, message) => {
    state = nextState;
    status.dataset.state = nextState;
    status.textContent = message;
    recovery.hidden = ["clean", "server-saved"].includes(nextState);
    if (restoreButton) restoreButton.hidden = !["stale-draft-awaiting-review", "conflict-requiring-resolution"].includes(nextState);
    if (discardButton) discardButton.hidden = !["stale-draft-awaiting-review", "conflict-requiring-resolution", "dirty", "saved-locally"].includes(nextState);
    if (continueButton) continueButton.hidden = nextState !== "conflict-requiring-resolution";
  };
  const showServerCopy = (fields) => {
    if (!serverCopy || !serverCopyContent) return;
    serverCopy.hidden = false;
    serverCopyContent.textContent = JSON.stringify(fields, null, 2);
  };
  const readDraft = (storageKey) => {
    const raw = localStorage.getItem(storageKey);
    if (!raw) return null;
    const draft = JSON.parse(raw);
    if (!draft || ![1, 2].includes(draft.version) || !draft.fields || typeof draft.fields !== "object") {
      localStorage.removeItem(storageKey);
      return null;
    }
    return draft;
  };

  if (conflictCopyContent && conflictSnapshot) {
    try { conflictCopyContent.textContent = JSON.stringify(JSON.parse(conflictSnapshot.textContent), null, 2); }
    catch (_error) { conflictCopyContent.textContent = "The latest saved copy could not be displayed."; }
  }

  try {
    let ownDraft = readDraft(key);
    let otherDrafts = [];
    for (let index = 0; index < localStorage.length; index += 1) {
      const storageKey = localStorage.key(index);
      if (!storageKey || !storageKey.startsWith(prefix) || storageKey === key) continue;
      const draft = readDraft(storageKey);
      if (draft) otherDrafts.push({ storageKey, draft });
    }
    otherDrafts.sort((a, b) => String(b.draft.savedAt || "").localeCompare(String(a.draft.savedAt || "")));
    if (hasServerVersion && form.dataset.draftErrors !== "true" && !conflictPage) {
      const unresolvedDrafts = [];
      for (const other of otherDrafts) {
        if (sameFields(other.draft.fields, serverFields)) localStorage.removeItem(other.storageKey);
        else unresolvedDrafts.push(other);
      }
      otherDrafts = unresolvedDrafts;
    }
    if (ownDraft && sameFields(ownDraft.fields, serverFields) && form.dataset.draftErrors !== "true" && !conflictPage) {
      localStorage.removeItem(key);
      ownDraft = null;
      if (hasServerVersion) setState("server-saved", "Server saved. The matching browser copy has been cleared.");
    }
    if (conflictPage) {
      selectedDraft = ownDraft || otherDrafts[0]?.draft || null;
      explicitRestore = Boolean(ownDraft);
      if (selectedDraft && !ownDraft && otherDrafts[0]) selectedDraft.storageKey = otherDrafts[0].storageKey;
      showServerCopy(conflictSnapshot ? JSON.parse(conflictSnapshot.textContent) : serverFields);
      setState("conflict-requiring-resolution", "Conflict requiring resolution. Compare the latest saved copy, then explicitly choose which draft to apply.");
    } else if (ownDraft) {
      selectedDraft = ownDraft;
      if (ownDraft.baseUpdatedAt !== originalBaseUpdatedAt) {
        showServerCopy(serverFields);
        setState("stale-draft-awaiting-review", "Stale draft awaiting review. Compare it with the current saved copy before restoring or discarding it.");
      } else if (sameFields(ownDraft.fields, serverFields) && form.dataset.draftErrors === "true") {
        setState("saved-locally", "Saved locally. Correct the validation errors and submit to save this intake on the server.");
      } else {
        setFields(ownDraft.fields);
        dirty = !sameFields(ownDraft.fields, serverFields);
        setState(dirty ? "saved-locally" : "clean", dirty
          ? `Saved locally. Recovered an unsaved draft from ${new Date(ownDraft.savedAt).toLocaleString()}.`
          : "Clean. No unsaved intake changes.");
      }
    } else if (otherDrafts.length) {
      selectedDraft = otherDrafts[0].draft;
      selectedDraft.storageKey = otherDrafts[0].storageKey;
      unresolvedOtherTab = true;
      showServerCopy(serverFields);
      setState("conflict-requiring-resolution", "Another tab has a saved browser draft. Restore it or explicitly continue with this tab before submitting.");
    } else if (hasServerVersion) {
      setState("server-saved", "Server saved. There are no unsaved browser changes.");
    } else if (state !== "server-saved") {
      setState("clean", "Clean. No unsaved intake changes.");
    }
  } catch (_error) {
    storageAvailable = false;
    setState("storage-unavailable", "Storage unavailable. This intake will save only when you submit it.");
  }

  const persist = () => {
    if (!storageAvailable || (!dirty && !explicitRestore) || discarding) return;
    setState("saving-locally", "Saving locally in this browser…");
    try {
      localStorage.setItem(key, JSON.stringify({
        version: 2,
        writerId: tabId,
        baseUpdatedAt: baseField?.value || "",
        savedAt: new Date().toISOString(),
        fields: getFields(),
      }));
      setState("saved-locally", "Saved locally in this browser. Submit to save these answers on the server.");
    } catch (_error) {
      storageAvailable = false;
      setState("storage-unavailable", "Storage unavailable. Submit the form to save your intake draft on the server.");
    }
  };

  const markDirty = () => {
    if (state === "stale-draft-awaiting-review" || (conflictPage && !explicitRestore) || unresolvedOtherTab) return;
    dirty = !sameFields(getFields(), serverFields);
    if (!storageAvailable) {
      setState("storage-unavailable", "Storage unavailable. Submit the form to save these intake changes on the server.");
      return;
    }
    if (!dirty) {
      try { localStorage.removeItem(key); } catch (_error) { /* storage may be disabled */ }
      setState("clean", "Clean. No unsaved intake changes.");
      return;
    }
    setState("dirty", "Dirty. Intake changes have not been saved yet.");
    clearTimeout(timer);
    timer = setTimeout(persist, 650);
  };
  form.addEventListener("input", markDirty);
  form.addEventListener("change", () => {
    markDirty();
    clearTimeout(timer);
    timer = setTimeout(persist, 250);
  });
  form.addEventListener("submit", (event) => {
    const resolvingConflict = event.submitter?.name === "resolve_conflict";
    if (state === "stale-draft-awaiting-review") {
      event.preventDefault();
      setState("stale-draft-awaiting-review", "Review the saved copy and restore or discard this stale draft before submitting.");
      return;
    }
    if ((conflictPage && !resolvingConflict) || unresolvedOtherTab) {
      event.preventDefault();
      setState("conflict-requiring-resolution", "Resolve the browser draft conflict before submitting this intake.");
      return;
    }
    clearTimeout(timer);
    if (resolvingConflict) explicitRestore = true;
    dirty = dirty || !sameFields(getFields(), serverFields);
    persist();
  });
  window.addEventListener("pagehide", () => {
    clearTimeout(timer);
    // A clean server form must never overwrite or manufacture a local draft.
    // Dirty data is already keyed per tab, so navigation cannot replace another tab's copy.
    if (dirty) persist();
  });
  restoreButton.addEventListener("click", () => {
    try {
      const draft = selectedDraft || readDraft(key);
      if (draft?.fields) {
        setFields(draft.fields);
        if (baseField) baseField.value = draft.baseUpdatedAt || "";
        explicitRestore = true;
        unresolvedOtherTab = false;
        dirty = !sameFields(draft.fields, serverFields);
        if (draft.storageKey && draft.storageKey !== key) {
          const replacement = { ...draft, version: 2, writerId: tabId };
          localStorage.setItem(key, JSON.stringify(replacement));
          localStorage.removeItem(draft.storageKey);
          selectedDraft = replacement;
        }
        restoreButton.hidden = true;
        setState("dirty", "Browser draft restored. Its original saved version is retained for conflict checks; submit to compare it with the server.");
        persist();
      }
    } catch (_error) {
      storageAvailable = false;
      setState("storage-unavailable", "The browser draft could not be restored or saved. The server copy remains unchanged; submit only after reviewing it.");
    }
  });
  discardButton.addEventListener("click", () => {
    discarding = true;
    try {
      localStorage.removeItem(key);
      if (selectedDraft?.storageKey && selectedDraft.storageKey !== key) localStorage.removeItem(selectedDraft.storageKey);
    } catch (_error) { /* storage may be disabled */ }
    window.location.reload();
  });
  continueButton?.addEventListener("click", () => {
    unresolvedOtherTab = false;
    selectedDraft = null;
    explicitRestore = true;
    dirty = !sameFields(getFields(), serverFields);
    setState(dirty ? "dirty" : "clean", dirty
      ? "Conflict reviewed. This tab's draft is separate; it will retain its original server version for conflict checks."
      : "Conflict reviewed. Continuing with the current saved copy in this tab.");
    persist();
  });
  window.addEventListener("storage", (event) => {
    if (!event.key || !event.key.startsWith(prefix) || event.key === key || !event.newValue) return;
    // A second remote change while this tab is already presenting a conflict
    // must not trigger another local write; that creates cross-tab ping-pong.
    if (unresolvedOtherTab) return;
    try {
      const draft = JSON.parse(event.newValue);
      if (!draft || draft.writerId === tabId) return;
      if (dirty) {
        clearTimeout(timer);
        persist();
      }
      selectedDraft = draft;
      selectedDraft.storageKey = event.key;
      unresolvedOtherTab = true;
      showServerCopy(draft.fields || serverFields);
      setState("conflict-requiring-resolution", "Another tab saved a browser draft. This tab's draft is preserved separately; restore one draft or explicitly continue here.");
    } catch (_error) {
      setState("conflict-requiring-resolution", "Another tab changed local draft storage. Review the saved copies before continuing.");
    }
  });
})();
