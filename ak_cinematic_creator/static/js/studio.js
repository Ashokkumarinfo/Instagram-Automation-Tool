(function () {
  "use strict";
  var csrf = function () {
    var m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.getAttribute("content") : "";
  };
  var genBtn = document.getElementById("genBtn");
  var regenBtn = document.getElementById("regenBtn");
  var genStatus = document.getElementById("genStatus");
  var applyBtn = document.getElementById("applyBtn");
  var editForm = document.getElementById("editForm");
  var editStatus = document.getElementById("editStatus");

  function postJson(url, body) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf() },
      body: JSON.stringify(body)
    }).then(function (r) { return r.json().then(function (d) { return { status: r.status, data: d }; }); });
  }

  function renderOptions(data) {
    var list = document.getElementById("optionList");
    if (!list) return;
    list.innerHTML = "";
    (data.options || []).forEach(function (o, idx) {
      var label = document.createElement("label");
      label.className = "option-card" + (idx === 0 ? " is-selected" : "");
      label.innerHTML =
        '<input type="radio" name="option" value="' + o.index + '"' + (idx === 0 ? " checked" : "") + '>' +
        '<div class="option-body">' +
          '<div class="option-head"><span class="pill pill-neutral">Option ' + (o.index + 1) + '</span>' +
            '<span class="muted small">' + (o.rationale || "") + '</span></div>' +
          '<p class="option-tagline">' + (o.tagline || "") + '</p>' +
          '<div class="option-captions">' +
            '<div><strong>தமிழ்</strong><p>' + (o.caption_tamil || "") + '</p></div>' +
            '<div><strong>English</strong><p>' + (o.caption_english || "") + '</p></div>' +
            '<div><strong>Tanglish</strong><p>' + (o.caption_tanglish || "") + '</p></div>' +
          '</div>' +
          '<div class="option-meta muted small"><span>' + (o.hashtags || "") + '</span>' +
            (o.cta ? ' · CTA: ' + o.cta : '') +
            (o.location_tag ? ' · 📍 ' + o.location_tag : '') +
          '</div>' +
        '</div>';
      list.appendChild(label);
    });
    var badge = document.getElementById("modelBadge");
    if (badge) badge.textContent = data.model || "";
    var panel = document.getElementById("optionsPanel");
    if (panel) panel.style.display = "";
    if (applyBtn) applyBtn.setAttribute("data-post", data.post_id);
    if (reqBtn) reqBtn.setAttribute("data-post", data.post_id);
    if (regenBtn) regenBtn.style.display = "";
    if (genBtn) genBtn.style.display = "none";
  }

  function doGenerate(mediaId) {
    if (genStatus) genStatus.textContent = "Generating…";
    if (genBtn) genBtn.disabled = true;
    postJson("/api/captions/generate", { media_id: mediaId }).then(function (res) {
      if (res.status !== 200) {
        if (genStatus) genStatus.textContent = "Failed: " + (res.data && res.data.description);
        if (genBtn) genBtn.disabled = false;
        return;
      }
      renderOptions(res.data);
      if (genStatus) genStatus.textContent = "Generated with " + (res.data.model || "model") + ".";
    }).catch(function () {
      if (genStatus) genStatus.textContent = "Request failed.";
      if (genBtn) genBtn.disabled = false;
    });
  }

  if (genBtn) {
    genBtn.addEventListener("click", function () {
      doGenerate(parseInt(genBtn.getAttribute("data-media"), 10));
    });
  }
  if (regenBtn) {
    regenBtn.addEventListener("click", function () {
      if (genStatus) genStatus.textContent = "Regenerating…";
      regenBtn.disabled = true;
      doGenerate(parseInt(regenBtn.getAttribute("data-media"), 10));
      regenBtn.disabled = false;
    });
  }

  if (applyBtn) {
    applyBtn.addEventListener("click", function () {
      var checked = document.querySelector('input[name="option"]:checked');
      if (!checked) return;
      var postId = applyBtn.getAttribute("data-post");
      applyBtn.disabled = true;
      postJson("/api/captions/select", { post_id: parseInt(postId, 10), option_index: parseInt(checked.value, 10) })
        .then(function (res) {
          applyBtn.disabled = false;
          if (res.status === 200) {
            if (genStatus) genStatus.textContent = "Selected option applied. Edit below if needed.";
            window.location.reload();
          } else {
            if (genStatus) genStatus.textContent = "Apply failed.";
          }
        });
    });
  }

  var reqBtn = document.getElementById("requestApprovalBtn");
  if (reqBtn) {
    reqBtn.addEventListener("click", function () {
      var postId = reqBtn.getAttribute("data-post");
      if (!postId) { alert("Generate captions first."); return; }
      reqBtn.disabled = true;
      postJson("/api/request-approval/" + postId, {}).then(function (res) {
        reqBtn.disabled = false;
        if (res && res.status === 200) {
          alert("Approval requested. See Pending Approval page.");
          window.location.href = "/pending";
        } else {
          alert("Failed: " + (res && res.data && res.data.description));
        }
      });
    });
  }
  if (editForm) {
    editForm.addEventListener("submit", function (e) {
      e.preventDefault();
      var fd = new FormData(editForm);
      var body = {};
      fd.forEach(function (v, k) { body[k] = v; });
      if (editStatus) editStatus.textContent = "Saving…";
      postJson("/api/captions/edit", body).then(function (res) {
        if (res.status === 200) {
          if (editStatus) editStatus.textContent = "Saved.";
        } else {
          if (editStatus) editStatus.textContent = "Save failed: " + (res.data && res.data.description);
        }
      });
    });
  }
})();
