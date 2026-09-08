const $ = (s) => document.querySelector(s);

const fileInput = $("#file");
const drop = $("#drop");
const fileLabel = $("#file-label");
const presetsEl = $("#presets");
const goBtn = $("#go");
const errEl = $("#err");
const resultEl = $("#result");
const srcImg = $("#src-img");
const outImg = $("#out-img");
const downloadEl = $("#download");

let selectedFile = null;
let selectedPreset = null;

function showErr(msg) {
  errEl.textContent = msg || "";
  errEl.hidden = !msg;
}

function updateGo() {
  goBtn.disabled = !(selectedFile && selectedPreset);
}

// --- 프리셋 버튼 로드 ---
fetch("/api/presets")
  .then((r) => r.json())
  .then((data) => {
    (data.presets || []).forEach((p) => {
      const b = document.createElement("button");
      b.className = "preset-btn";
      b.textContent = p.name;
      b.dataset.id = p.id;
      b.addEventListener("click", () => {
        selectedPreset = p.id;
        document.querySelectorAll(".preset-btn").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
        updateGo();
      });
      presetsEl.appendChild(b);
    });
  })
  .catch(() => showErr("프리셋을 불러오지 못했습니다."));

// --- 파일 선택 ---
function setFile(f) {
  if (!f) return;
  if (!f.type.startsWith("image/")) { showErr("이미지 파일만 가능합니다."); return; }
  if (f.size > 10 * 1024 * 1024) { showErr("이미지는 최대 10MB 입니다."); return; }
  selectedFile = f;
  fileLabel.textContent = f.name;
  drop.classList.add("has-file");
  showErr("");
  srcImg.src = URL.createObjectURL(f);
  updateGo();
}

fileInput.addEventListener("change", () => setFile(fileInput.files[0]));
drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("drag"); });
drop.addEventListener("dragleave", () => drop.classList.remove("drag"));
drop.addEventListener("drop", (e) => {
  e.preventDefault();
  drop.classList.remove("drag");
  setFile(e.dataTransfer.files[0]);
});

// --- 생성 ---
goBtn.addEventListener("click", async () => {
  if (!selectedFile || !selectedPreset) return;
  showErr("");
  goBtn.disabled = true;
  goBtn.classList.add("loading");
  goBtn.textContent = "적용 중… (몇 초 걸립니다)";

  const fd = new FormData();
  fd.append("image", selectedFile);
  fd.append("preset", selectedPreset);

  try {
    const r = await fetch("/api/caricature", { method: "POST", body: fd });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || "생성 실패");
    outImg.src = data.url + "?t=" + Date.now();
    downloadEl.href = data.url;
    resultEl.hidden = false;
    resultEl.scrollIntoView({ behavior: "smooth" });
  } catch (e) {
    showErr(e.message || "생성에 실패했습니다.");
  } finally {
    goBtn.classList.remove("loading");
    goBtn.textContent = "필터 적용";
    updateGo();
  }
});
