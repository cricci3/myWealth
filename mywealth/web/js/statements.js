/* Bank statements: explicit format per file, local preview and atomic confirmation. */
import { $, $$, activeAccounts, api, changed, confirmDialog, dateFmt, esc, loadAccounts, openDialog, options, toast } from "./core.js";
import { bankImportDialog } from "./csvimport.js";

export async function statementImportDialog() {
  await loadAccounts();
  const accounts = activeAccounts().filter((account) => account.behavior !== "investment");
  if (!accounts.length) { toast("Crea prima un conto non investimento.", true); return; }
  const formats = await api("GET", "/api/statements/formats");
  let files = [], result = null;
  const saved = {};
  const excluded = new Set();
  return openDialog({
    title: "Importa estratti conto", wide: true, submitLabel: "Conferma import",
    render(body, { dialog }) {
      body.innerHTML = `<p class="dlg-note">Seleziona o trascina file .csv/.xlsx. Scegli la banca per ciascun file: non viene rilevata dal nome. Trasferimenti e titoli richiedono una decisione esplicita.</p>
        <div class="card" data-drop style="padding:1rem;border:1px dashed var(--muted)">
          <label class="field">Seleziona file<input data-pick type="file" multiple accept=".csv,.xlsx" class="file-input"></label>
          <span class="muted small">Oppure trascina qui i file</span></div>
        <div data-files></div><div data-preview></div>`;
      const submit = $('button[type="submit"]', dialog);
      submit.disabled = true;
      const render = () => {
        $("[data-files]", body).innerHTML = files.map((f, i) => `<div class="card" style="padding:1rem;margin:.6rem 0">
          <div class="row-actions"><b>${esc(f.name)}</b><span class="muted">${Math.ceil(f.size / 1024)} KB</span><span class="spacer"></span>
            <button class="btn btn-sm" data-remove="${i}" type="button">Rimuovi</button></div>
          <div class="grid2"><label class="field">Banca<select data-format="${i}"><option value="">Scegli una banca</option>
            ${Object.entries(formats).map(([key, label]) => `<option value="${esc(key)}" ${f.format === key ? "selected" : ""}>${esc(label)}</option>`).join("")}
            <option value="other" ${f.format === "other" ? "selected" : ""}>Altro formato (mappa colonne)</option></select></label>
          <label class="field">Conto<select data-account="${i}"><option value="">Scegli un conto</option>${options(accounts, f.account_id || "", (a) => `${a.name} · ${a.currency}`)}</select></label></div>
          <div data-links="${i}"></div></div>`).join("");
        $$('[data-remove]', body).forEach((el) => el.onclick = () => { files.splice(Number(el.dataset.remove), 1); excluded.clear(); result = null; render(); });
        $$('[data-format]', body).forEach((el) => el.onchange = () => {
          const f = files[Number(el.dataset.format)]; f.format = el.value; f.inspected = false; f.account_links = {};
          f.account_id = saved[f.format] || ""; result = null; render();
          if (f.format === "other") { files.splice(files.indexOf(f), 1); render(); bankImportDialog(); }
          else if (f.format) preview();
        });
        $$('[data-account]', body).forEach((el) => el.onchange = () => {
          const f = files[Number(el.dataset.account)]; f.account_id = el.value;
          saved[f.format] = el.value; result = null; preview();
        });
        submit.disabled = true;
      };
      const payload = () => ({ files: files.map((f) => ({ filename: f.name, format: f.format, account_id: f.account_id,
        account_links: f.account_links || {}, content: f.content })), decisions: [...excluded].map((key) => ({
          file_index: Number(key.split(":")[0]), row_index: Number(key.split(":")[1]), exclude: true,
        })) });
      let sequence = 0;
      const preview = async () => {
        const current = ++sequence;
        result = null; submit.disabled = true;
        const box = $("[data-preview]", body);
        if (!files.length || files.some((f) => !f.format || !f.account_id)) { box.innerHTML = ""; return; }
        try {
          for (const f of files) {
            if (!f.inspected) {
              const info = await api("POST", "/api/statements/inspect", {
                filename: f.name, format: f.format, content: f.content,
              });
              if (current !== sequence) return;
              f.inspected = true;
              f.account_links ||= {};
              for (const name of info.raw_accounts) {
                f.account_links[name] = info.links[name] || f.account_id;
              }
            }
          }
          const report = await api("POST", "/api/statements/preview", payload());
          if (current !== sequence) return;
          result = report;
          files.forEach((f, i) => {
            const names = [...new Set(report.rows.filter((row) => row.file_index === i).map((row) => row.raw_account).filter(Boolean))];
            $(`[data-links="${i}"]`, body).innerHTML = names.map((name, j) => `<label class="field">${esc(name)}<select data-link="${i}:${j}">${options(accounts, f.account_links[name])}</select></label>`).join("");
            $$('[data-link]', $(`[data-links="${i}"]`, body)).forEach((select) => select.onchange = async () => {
              const name = names[Number(select.dataset.link.split(":")[1])];
              f.account_links[name] = select.value;
              preview();
            });
          });
          const labels = { new: "Nuove", already_present: "Già presenti", skipped: "Saltate", error: "Errori", transfer_candidate: "Da decidere" };
          box.innerHTML = `<div class="import-summary">${Object.entries(report.counts).map(([key, count]) => `<span>${esc(labels[key] || key)}: <b>${count}</b></span>`).join("")}</div>
            <div class="table-card preview-table"><div><table class="table compact"><thead><tr><th>File</th><th>Data</th><th>Conto</th><th>Descrizione</th><th>Importo</th><th>Esito</th></tr></thead>
            <tbody>${report.rows.map((row) => `<tr class="${row.status === "error" ? "row-error" : ""}"><td>${esc(files[row.file_index].name)}</td><td>${dateFmt(row.date)}</td>
              <td>${esc(accounts.find((a) => a.id === row.account_id)?.name || row.raw_account)}</td><td>${esc(row.description)}</td>
              <td>${row.amount_minor == null ? "—" : esc(row.amount)}</td>
              <td>${esc(row.error || labels[row.status] || row.status)} ${["transfer_candidate", "error"].includes(row.status) || excluded.has(`${row.file_index}:${row.row_index}`) ? `<label class="check"><input type="checkbox" data-exclude data-file="${row.file_index}" data-row="${row.row_index}" ${excluded.has(`${row.file_index}:${row.row_index}`) ? "checked" : ""}>Escludi</label>` : ""}</td></tr>`).join("")}</tbody></table></div></div>`;
          $$('[data-exclude]', box).forEach((el) => el.onchange = () => {
            const key = `${el.dataset.file}:${el.dataset.row}`;
            if (el.checked) excluded.add(key); else excluded.delete(key);
            result = null;
            submit.disabled = true;
            preview();
          });
          submit.disabled = !report.can_confirm || !report.counts.new;
        } catch (error) {
          if (current !== sequence) return;
          box.innerHTML = `<div class="dlg-error">${esc(error.message)}</div>`;
        }
      };
      async function add(incoming) {
        for (const f of incoming) {
          if (!/\.(csv|xlsx)$/i.test(f.name)) { toast(`File non supportato: ${f.name}`, true); continue; }
          const bytes = new Uint8Array(await f.arrayBuffer());
          let binary = "";
          for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
          files.push({ name: f.name, size: f.size, content: btoa(binary), format: "", account_id: "" });
        }
        render();
      }
      $("[data-pick]", body).onchange = (event) => add(event.target.files);
      const drop = $("[data-drop]", body);
      drop.ondragover = (event) => event.preventDefault();
      drop.ondrop = (event) => { event.preventDefault(); add(event.dataTransfer.files); };
      render();
      dialog._statementPayload = payload;
      dialog._statementValid = () => Boolean(result?.can_confirm);
    },
    async onSubmit(form) {
      const dialog = form.closest("dialog");
      if (!dialog._statementValid()) throw new Error("Controlla prima l'anteprima.");
      const report = await api("POST", "/api/statements/confirm", dialog._statementPayload());
      for (const file of files) {
        for (const [raw_account, account_id] of Object.entries(file.account_links || {})) {
          try { await api("POST", "/api/statements/links", { format: file.format, raw_account, account_id }); }
          catch (error) { toast(`Associazione conto non salvata: ${error.message}`, true); }
        }
      }
      await loadAccounts(); changed("import");
      toast(`${report.imported} operazioni importate, ${report.already_present} già presenti`);
      return report;
    },
  });
}

export async function statementBatchesDialog() {
  const batches = await api("GET", "/api/statements/batches");
  return openDialog({ title: "Lotti estratti conto", wide: true,
    render(body) {
      body.innerHTML = batches.length ? batches.map((batch) => `<div class="row-actions card" style="padding:.7rem;margin:.5rem 0">
        <span>${esc(batch.account_name)} · ${esc(batch.filename)} · ${batch.row_count} righe · ${dateFmt(batch.last_date)}</span>
        <span class="spacer"></span><button class="btn btn-sm" data-undo="${batch.id}" type="button">Annulla import</button></div>`).join("")
        : `<p>Nessun lotto importato.</p>`;
      $$('[data-undo]', body).forEach((button) => button.onclick = async () => {
        const batch = batches.find((x) => x.id === Number(button.dataset.undo));
        if (!await confirmDialog("Annulla import", `Eliminare ${batch.row_count} operazioni del lotto ${esc(batch.filename)}? Anche eventuali modifiche saranno eliminate.`, { confirmLabel: "Annulla import" })) return;
        try { await api("DELETE", `/api/statements/batches/${batch.id}`); await loadAccounts(); changed("import"); button.closest(".card").remove(); toast("Import annullato"); }
        catch (error) { toast(error.message, true); }
      });
    },
  });
}
