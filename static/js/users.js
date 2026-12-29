// Admin users + permissions (Users tab).
// Classic scripts share one scope; order in templates/index.html matters (main.js last).
  // ---------- admin users + permissions ----------
  const PERM_LABEL = Object.fromEntries(["report", "import", "send", "expiry", "fill_id", "export", "users"].map((k) => [k, tt("perm." + k)]));
  let dlgMode = null, dlgUser = null;
  async function loadUsers() {
    try {
      const d = await api("/api/users"), body = $("#uRows"); body.replaceChildren();
      for (const u of d.users) {
        const tr = document.createElement("tr");
        const c = el("div", "cell-user"); c.append(avatar(u.username), el("span", "", u.username + (u.me ? "  " + tt("(you)") : ""))); td(tr, c);
        td(tr, el("span", "badge " + (u.active ? "b-sent" : "b-failed"), u.active ? tt("Active") : tt("Disabled")));
        const tags = el("div", "perm-tags"); if (u.main) tags.append(el("span", "", tt("Main admin · all"))); else if (!u.permissions.length) tags.append(el("span", "", tt("— none —")));
        else u.permissions.forEach((p) => tags.append(el("span", "", PERM_LABEL[p] || p))); td(tr, tags);
        td(tr, u.created_at || "—", "hide-sm"); td(tr, u.last_login || "—", "hide-sm");
        const box = el("div", "row-btns"), act = (label, cls, fn) => { const b = el("button", "btn sm " + cls, label); b.type = "button"; b.onclick = fn; box.appendChild(b); };
        if (!u.main) act(tt("Permissions"), "", () => openDlg("perms", u));
        act(tt("Reset password"), "", () => openDlg("reset", u));
        if (!u.me) {
          act(u.active ? tt("Disable") : tt("Enable"), "", async () => { try { await api(`/api/users/${u.id}/active`, { method: "POST", body: JSON.stringify({ active: !u.active }) }); loadUsers(); } catch (e) { say("error", e.message); } });
          act(tt("Delete"), "danger", async () => { if (!confirm(tt("Delete user \"{u}\"?", { u: u.username }))) return; try { await api(`/api/users/${u.id}/delete`, { method: "POST", body: "{}" }); loadUsers(); } catch (e) { say("error", e.message); } });
        }
        td(tr, box); body.appendChild(tr);
      }
    } catch (e) { say("error", e.message); }
    loadKeys();
  }
  const permBoxes = () => [...document.querySelectorAll("#uPerms input[type=checkbox]")];
  function openDlg(mode, u) {
    dlgMode = mode; dlgUser = u; $("#uErr").hidden = true; $("#uPass").value = "";
    $("#uTitle").textContent = mode === "add" ? tt("Add user") : mode === "perms" ? tt("Permissions: {u}", { u: u.username }) : tt("Reset password: {u}", { u: u.username });
    $("#uName").value = u ? u.username : ""; $("#uName").disabled = mode !== "add";
    $("#uPassRow").hidden = mode === "perms"; $("#uPerms").hidden = mode === "reset";
    const have = new Set(mode === "perms" ? u.permissions : ["report", "import", "send", "expiry", "fill_id", "export"]);   // new users: everything except Admin
    permBoxes().forEach((b) => { b.checked = have.has(b.value); });
    $("#uDlg").showModal(); (mode === "add" ? $("#uName") : mode === "reset" ? $("#uPass") : $("#uSave")).focus();
  }
  async function saveDlg() {
    const perms = permBoxes().filter((b) => b.checked).map((b) => b.value);
    try {
      if (dlgMode === "add") await api("/api/users", { method: "POST", body: JSON.stringify({ username: $("#uName").value, password: $("#uPass").value, permissions: perms }) });
      else if (dlgMode === "perms") await api(`/api/users/${dlgUser.id}/permissions`, { method: "POST", body: JSON.stringify({ permissions: perms }) });
      else await api(`/api/users/${dlgUser.id}/password`, { method: "POST", body: JSON.stringify({ password: $("#uPass").value }) });
      $("#uDlg").close(); say("ok", tt(dlgMode === "add" ? "User created." : dlgMode === "perms" ? "Permissions saved." : "Password changed.")); loadUsers();
    } catch (e) { $("#uErr").textContent = e.message; $("#uErr").hidden = false; }
  }
  $("#uAdd").onclick = () => openDlg("add", null);
  $("#uSave").onclick = saveDlg; $("#uCancel").onclick = () => $("#uDlg").close();
  $("#uPass").addEventListener("keydown", (ev) => { if (ev.key === "Enter") saveDlg(); });

  // ---------- API keys (other websites) ----------
  async function loadKeys() {
    try {
      const d = await api("/api/apikeys"), body = $("#kRows"); body.replaceChildren();
      $("#kEmpty").hidden = d.keys.length > 0 || d.legacy.length > 0;
      for (const k of d.keys) {
        const tr = document.createElement("tr");
        td(tr, k.name); const code = el("code", "keytxt", k.api_key); td(tr, code);
        const tags = el("div", "perm-tags"); k.permissions.forEach((p) => tags.append(el("span", "", tt("kperm." + p)))); td(tr, tags);
        td(tr, el("span", "badge " + (k.active ? "b-sent" : "b-failed"), k.active ? tt("Active") : tt("Disabled")));
        const lu = td(tr, k.last_used || "—"); lu.title = tt("Created") + ": " + (k.created_at || "—");
        const box = el("div", "row-btns"), act = (label, cls, fn) => { const b = el("button", "btn sm " + cls, label); b.type = "button"; b.onclick = fn; box.appendChild(b); };
        act(tt("Copy key"), "", () => copyText(k.api_key));
        act(tt("Permissions"), "", () => openKeyPerms(k));
        act(tt("New secret"), "", async () => {
          if (!confirm(tt("Make a new secret for \"{u}\"? The old secret stops working at once.", { u: k.name }))) return;
          try { showKey(k.name, await api(`/api/apikeys/${k.id}/secret`, { method: "POST", body: "{}" })); } catch (e) { say("error", e.message); }
        });
        act(k.active ? tt("Disable") : tt("Enable"), "", async () => { try { await api(`/api/apikeys/${k.id}/active`, { method: "POST", body: JSON.stringify({ active: !k.active }) }); loadKeys(); } catch (e) { say("error", e.message); } });
        act(tt("Delete"), "danger", async () => {
          if (!confirm(tt("Delete API key \"{u}\"?", { u: k.name }))) return;
          try { await api(`/api/apikeys/${k.id}`, { method: "DELETE" }); loadKeys(); } catch (e) { say("error", e.message); }
        });
        td(tr, box); body.appendChild(tr);
      }
      for (const n of d.legacy) { const tr = document.createElement("tr"); td(tr, n); td(tr, el("span", "muted small", tt("From the API_KEYS setting (key not shown)"))); const lt = el("div", "perm-tags"); lt.append(el("span", "", tt("kperm.send"))); td(tr, lt); td(tr, el("span", "badge b-sent", tt("Active"))); td(tr, "—"); td(tr, ""); body.appendChild(tr); }
    } catch (e) { say("error", e.message); }
  }
  async function copyText(text) {
    try { await navigator.clipboard.writeText(text); say("ok", tt("Copied.")); }
    catch (e) { const i = el("textarea"); i.value = text; document.body.appendChild(i); i.select(); try { document.execCommand("copy"); say("ok", tt("Copied.")); } catch (x) { say("error", tt("Select the text and copy it yourself.")); } i.remove(); }
  }
  function showKey(name, d) {
    $("#kShowTitle").textContent = tt("API key: {u}", { u: name });
    $("#kShowKey").value = d.api_key; $("#kShowSecret").value = d.api_secret; $("#kShowDlg").showModal(); loadKeys();
  }
  const keyBoxes = (id) => [...document.querySelectorAll(`#${id} input[type=checkbox]`)];
  const keyPerms = (id) => keyBoxes(id).filter((b) => b.checked).map((b) => b.value);
  $("#kAdd").onclick = () => { $("#kName").value = ""; $("#kErr").hidden = true; keyBoxes("kPerms").forEach((b) => { b.checked = b.value === "send"; }); $("#kDlg").showModal(); $("#kName").focus(); };
  let permKey = null;
  function openKeyPerms(k) {
    permKey = k; $("#kPermErr").hidden = true; $("#kPermTitle").textContent = tt("Permissions: {u}", { u: k.name });
    keyBoxes("kPerms2").forEach((b) => { b.checked = k.permissions.includes(b.value); }); $("#kPermDlg").showModal();
  }
  $("#kPermCancel").onclick = () => $("#kPermDlg").close();
  $("#kPermSave").onclick = async () => {
    try { await api(`/api/apikeys/${permKey.id}/permissions`, { method: "POST", body: JSON.stringify({ permissions: keyPerms("kPerms2") }) }); $("#kPermDlg").close(); say("ok", tt("Permissions saved.")); loadKeys(); }
    catch (e) { $("#kPermErr").textContent = e.message; $("#kPermErr").hidden = false; }
  };
  $("#kCancel").onclick = () => $("#kDlg").close();
  async function createKey() {
    try { const d = await api("/api/apikeys", { method: "POST", body: JSON.stringify({ name: $("#kName").value, permissions: keyPerms("kPerms") }) }); $("#kDlg").close(); showKey(d.name, d); }
    catch (e) { $("#kErr").textContent = e.message; $("#kErr").hidden = false; }
  }
  $("#kSave").onclick = createKey; $("#kName").addEventListener("keydown", (ev) => { if (ev.key === "Enter") createKey(); });
  document.querySelectorAll("[data-copy]").forEach((b) => { b.onclick = () => copyText($("#" + b.dataset.copy).value); });
  $("#kShowClose").onclick = () => { $("#kShowSecret").value = ""; $("#kShowDlg").close(); };   // the secret is not kept on the page
  $("#kShowDlg").addEventListener("close", () => { $("#kShowSecret").value = ""; });
