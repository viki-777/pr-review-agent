import { NextRequest, NextResponse } from "next/server";
import { timingSafeEqual } from "node:crypto";

export function proxy(request: NextRequest) {
  const username = process.env.DASHBOARD_USERNAME ?? "operator";
  const password = process.env.DASHBOARD_PASSWORD;
  if (!password || password.length < 16) {
    return new NextResponse("Configure DASHBOARD_PASSWORD before starting the dashboard.", { status: 503 });
  }
  const expected = Buffer.from(`Basic ${Buffer.from(`${username}:${password}`).toString("base64")}`);
  const actual = Buffer.from(request.headers.get("authorization") ?? "");
  if (expected.length !== actual.length || !timingSafeEqual(expected, actual)) {
    return new NextResponse("Authentication required", { status: 401, headers: { "WWW-Authenticate": 'Basic realm="PR Review"' } });
  }
  if (!["GET", "HEAD", "OPTIONS"].includes(request.method)) {
    if (request.headers.get("origin") !== request.nextUrl.origin) {
      return new NextResponse("Invalid request origin", { status: 403 });
    }
  }
  return NextResponse.next();
}

export const config = { matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"] };
