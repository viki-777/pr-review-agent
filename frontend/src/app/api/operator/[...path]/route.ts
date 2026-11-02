import { NextRequest, NextResponse } from "next/server";

export async function POST(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  const { path } = await context.params;
  const route = path.join("/");
  if (!/^(reviews\/[0-9a-f-]{36}\/decision|findings\/[0-9a-f-]{36}\/feedback|jobs\/[0-9a-f-]{36}\/retry|rules)$/.test(route)) {
    return NextResponse.json({ detail: "Unknown action" }, { status: 404 });
  }
  const token = process.env.HITL_API_TOKEN;
  if (!token) return NextResponse.json({ detail: "Operator API is not configured" }, { status: 503 });
  const body = await request.text();
  if (body.length > 12000) return NextResponse.json({ detail: "Request too large" }, { status: 413 });
  try {
    const upstream = await fetch(`${process.env.BACKEND_URL ?? "http://127.0.0.1:8000"}/operator/${route}`, {
      method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body, signal: AbortSignal.timeout(60000), cache: "no-store",
    });
    if (upstream.status >= 500) return NextResponse.json({ detail: "Action could not be confirmed. Refresh the review before retrying." }, { status: 502 });
    return NextResponse.json(await upstream.json(), { status: upstream.status });
  } catch {
    return NextResponse.json({ detail: "Action could not be confirmed. Refresh the review before retrying." }, { status: 502 });
  }
}
