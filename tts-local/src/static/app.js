(() => {
  const textEl = document.getElementById("text");
  const counterEl = document.getElementById("counter");
  const speakBtn = document.getElementById("speak");
  const clearBtn = document.getElementById("clear");
  const statusEl = document.getElementById("status");
  const resultEl = document.getElementById("result");
  const playerEl = document.getElementById("player");
  const downloadEl = document.getElementById("download");

  let maxChars = 5000;
  let audioUrl = null;

  function setStatus(message, isError = false) {
    statusEl.textContent = message;
    statusEl.classList.toggle("error", isError);
  }

  function updateCounter() {
    const length = textEl.value.length;
    counterEl.textContent = `${length} / ${maxChars}`;
    counterEl.classList.toggle("over", length > maxChars);
    speakBtn.disabled = length === 0 || length > maxChars || speakBtn.dataset.busy === "1";
  }

  function setBusy(busy) {
    speakBtn.dataset.busy = busy ? "1" : "0";
    speakBtn.textContent = busy ? "Generating..." : "Speak";
    updateCounter();
  }

  async function loadHealth() {
    try {
      const response = await fetch("/api/health");
      const health = await response.json();
      maxChars = health.max_chars;
      if (!health.model_loaded) {
        setStatus("Voice model not found. Run scripts/download_voice.py, then restart the server.", true);
      }
    } catch {
      setStatus("Cannot reach the local server.", true);
    }
    updateCounter();
  }

  async function speak() {
    const text = textEl.value.trim();
    if (!text) return;

    setBusy(true);
    setStatus("Generating speech...");
    try {
      const response = await fetch("/api/speak", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body.detail || `Request failed (${response.status})`);
      }

      const blob = await response.blob();
      if (audioUrl) URL.revokeObjectURL(audioUrl);
      audioUrl = URL.createObjectURL(blob);
      playerEl.src = audioUrl;
      downloadEl.href = audioUrl;
      resultEl.hidden = false;
      setStatus("");
      playerEl.play().catch(() => {});
    } catch (error) {
      setStatus(error.message, true);
    } finally {
      setBusy(false);
    }
  }

  clearBtn.addEventListener("click", () => {
    textEl.value = "";
    updateCounter();
    textEl.focus();
  });
  speakBtn.addEventListener("click", speak);
  textEl.addEventListener("input", updateCounter);
  textEl.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && !speakBtn.disabled) {
      speak();
    }
  });

  updateCounter();
  loadHealth();
})();
