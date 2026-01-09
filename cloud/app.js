document.addEventListener("DOMContentLoaded", function () {
    const fmt = (v, unit = "") => (v === null || v === undefined) ? "--" : `${v}${unit}`;
  
    async function getJSON(url) {
      const r = await fetch(url, { cache: "no-store" });
      return await r.json();
    }
  
    // ---------- UI helpers ----------
    const liveDot = document.getElementById("liveDot");
    const liveText = document.getElementById("liveText");
    const lastUpdated = document.getElementById("lastUpdated");
    const sourceIp = document.getElementById("sourceIp");
  
    function setLiveState(state) {
      // state: "live" | "warming" | "offline"
      if (!liveDot || !liveText) return;
  
      if (state === "live") {
        liveDot.style.background = "#20c997";
        liveText.textContent = "live";
      } else if (state === "offline") {
        liveDot.style.background = "#dc3545";
        liveText.textContent = "offline";
      } else {
        liveDot.style.background = "#adb5bd";
        liveText.textContent = "warming up";
      }
    }
  
    // ---------- Chart setup ----------
    function mkLineChart(canvasId, label) {
      const ctx = document.getElementById(canvasId);
      if (!ctx) return null;
  
      return new Chart(ctx, {
        type: "line",
        data: { labels: [], datasets: [{ label, data: [], tension: 0.25, pointRadius: 0 }] },
        options: {
          responsive: true,
          animation: false,
          plugins: {
            legend: { display: false },
            tooltip: { intersect: false, mode: "index" }
          },
          scales: {
            x: { display: false },
            y: { ticks: { maxTicksLimit: 5 } }
          }
        }
      });
    }
  
    const tempChart = mkLineChart("tempChart", "Temp (°C)");
    const humChart  = mkLineChart("humChart", "Humidity (%)");
    const presChart = mkLineChart("presChart", "Pressure (hPa)");
  
    const mqChartEl = document.getElementById("mqChart");
    const mqChart = mqChartEl ? new Chart(mqChartEl, {
      type: "line",
      data: {
        labels: [],
        datasets: [
          { label: "MQ Volt (V)", data: [], tension: 0.25, pointRadius: 0 },
          { label: "eCO₂ (ppm)", data: [], tension: 0.25, pointRadius: 0 },
        ]
      },
      options: {
        responsive: true,
        animation: false,
        plugins: { legend: { display: true } },
        scales: { x: { display: false }, y: { ticks: { maxTicksLimit: 5 } } }
      }
    }) : null;
  
    function pushPoint(chart, label, value, max = 180) {
      if (!chart) return;
      chart.data.labels.push(label);
      chart.data.datasets[0].data.push(value);
      if (chart.data.labels.length > max) {
        chart.data.labels.shift();
        chart.data.datasets[0].data.shift();
      }
      chart.update();
    }
  
    function pushPoint2(chart, label, v1, v2, max = 180) {
      if (!chart) return;
      chart.data.labels.push(label);
      chart.data.datasets[0].data.push(v1);
      chart.data.datasets[1].data.push(v2);
      if (chart.data.labels.length > max) {
        chart.data.labels.shift();
        chart.data.datasets[0].data.shift();
        chart.data.datasets[1].data.shift();
      }
      chart.update();
    }
  
    // ---------- Live refresh ----------
    async function refreshLive() {
      try {
        const latest = await getJSON("/api/latest");
  
        if (latest.status === "warming_up") {
          setLiveState("warming");
          return;
        }
  
        // Update header metadata
        setLiveState("live");
        if (lastUpdated) {
          const ts = latest.ts ? new Date(latest.ts * 1000) : new Date();
          lastUpdated.textContent = ts.toLocaleString();
        }
        if (sourceIp) sourceIp.textContent = latest.source_ip ?? "--";
  
        // Update metric cards
        document.getElementById("tAht").textContent = fmt(latest.aht_temp_c?.toFixed(2), " °C");
        document.getElementById("hum").textContent  = fmt(latest.humidity_pct?.toFixed(1), " %");
        document.getElementById("pres").textContent = fmt(latest.pressure_hpa?.toFixed(1), " hPa");
        document.getElementById("eco2").textContent = fmt(Math.round(latest.eco2_ppm), " ppm");
        document.getElementById("iaq").textContent  = fmt(latest.iaq_index);
  
        const label = latest.ts
          ? new Date(latest.ts * 1000).toLocaleTimeString()
          : new Date().toLocaleTimeString();
  
        // Update charts
        pushPoint(tempChart, label, latest.aht_temp_c);
        pushPoint(humChart,  label, latest.humidity_pct);
        pushPoint(presChart, label, latest.pressure_hpa);
        pushPoint2(mqChart,  label, latest.mq_volt, latest.eco2_ppm);
  
      } catch (e) {
        setLiveState("offline");
      }
    }
  
    // ---------- Minute table modal ----------
    const showLastBtn = document.getElementById("showLastBtn");
    const lastDataTable = document.getElementById("lastDataTable");
    const lastDataMeta = document.getElementById("lastDataMeta");
    const modalEl = document.getElementById("lastDataModal");
    const modal = modalEl ? new bootstrap.Modal(modalEl) : null;
  
    let modalTimer = null;
  
    function td(v) { return (v === null || v === undefined) ? "--" : String(v); }
    function num(v, digits = 2) { return (typeof v === "number") ? v.toFixed(digits) : "--"; }
  
    async function loadMinuteTable() {
      const rows = await getJSON("/api/minute?n=15"); // show last 15 minutes
      lastDataTable.innerHTML = "";
  
      if (!rows || rows.length === 0) {
        lastDataMeta.textContent = "No minute snapshots yet (wait up to 1 minute after first ingest).";
        lastDataTable.innerHTML = `<tr><td colspan="8">--</td></tr>`;
        return;
      }
  
      rows.reverse(); // oldest -> newest
      const newest = rows[rows.length - 1];
      const newestMinute = newest.minute_ts ? new Date(newest.minute_ts * 1000).toLocaleString() : "--";
      lastDataMeta.textContent = `Showing ${rows.length} minute snapshots. Latest minute: ${newestMinute}`;
  
      for (const r of rows) {
        const minuteStr = r.minute_ts ? new Date(r.minute_ts * 1000).toLocaleTimeString() : "--";
  
        lastDataTable.insertAdjacentHTML("beforeend", `
          <tr>
            <td style="white-space:nowrap;">${minuteStr}</td>
            <td>${num(r.aht_temp_c, 2)}</td>
            <td>${num(r.humidity_pct, 1)}</td>
            <td>${num(r.pressure_hpa, 1)}</td>
            <td>${num(r.mq_volt, 3)}</td>
            <td>${(typeof r.eco2_ppm === "number") ? Math.round(r.eco2_ppm) : "--"}</td>
            <td>${td(r.iaq_index)}</td>
            <td style="white-space:nowrap;">${td(r.source_ip)}</td>
          </tr>
        `);
      }
    }
  
    if (showLastBtn && modal) {
      showLastBtn.addEventListener("click", async () => {
        await loadMinuteTable();
        modal.show();
      });
    }
  
    if (modalEl) {
      modalEl.addEventListener("shown.bs.modal", () => {
        if (modalTimer) clearInterval(modalTimer);
        modalTimer = setInterval(loadMinuteTable, 60000);
      });
      modalEl.addEventListener("hidden.bs.modal", () => {
        if (modalTimer) clearInterval(modalTimer);
        modalTimer = null;
      });
    }
  
    // Calibration button (cloud not supported)
    const calBtn = document.getElementById("calBtn");
    if (calBtn) {
      calBtn.addEventListener("click", async () => {
        calBtn.disabled = true;
        calBtn.textContent = "Not supported on cloud";
        setTimeout(() => {
          calBtn.disabled = false;
          calBtn.textContent = "Calibrate MQ135 (60s)";
        }, 2000);
      });
    }
  
    // Start live updates
    setInterval(refreshLive, 1000);
    refreshLive();
  });