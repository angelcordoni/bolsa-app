// Endpoint disparado por Vercel Cron para ejecutar el workflow de Reporte de Mercado en GitHub Actions.
const { send } = require("./_lib");

module.exports = async (req, res) => {
  const cronSecret = process.env.CRON_SECRET;
  if (cronSecret) {
    const auth = req.headers.authorization || "";
    const querySecret = (req.query && req.query.secret) || "";
    if (auth !== `Bearer ${cronSecret}` && querySecret !== cronSecret) {
      return send(res, 401, { error: "No autorizado" }, 0);
    }
  }

  const ghPat = process.env.GH_PAT;
  if (!ghPat) {
    return send(res, 500, { error: "Falta configurar la variable GH_PAT en Vercel" }, 0);
  }

  const repo = process.env.GH_REPO || "angelcordoni/bolsa-app";
  const workflow = process.env.GH_WORKFLOW || "daily-report.yml";
  const ref = process.env.GH_REF || "main";

  try {
    const r = await fetch(
      `https://api.github.com/repos/${repo}/actions/workflows/${workflow}/dispatches`,
      {
        method: "POST",
        headers: {
          Authorization: `Bearer ${ghPat}`,
          Accept: "application/vnd.github+json",
          "X-GitHub-Api-Version": "2022-11-28",
          "User-Agent": "bolsa-app-vercel-cron",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ ref }),
      }
    );

    if (!r.ok) {
      const detail = await r.text().catch(() => "");
      return send(res, 502, { error: `GitHub API HTTP ${r.status}`, detail }, 0);
    }

    return send(res, 200, { ok: true, triggered_at: new Date().toISOString(), repo, workflow, ref }, 0);
  } catch (e) {
    return send(res, 500, { error: e.message }, 0);
  }
};
