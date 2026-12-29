import { NextResponse } from "next/server";
import { z } from "zod";
import {
  createProviderConnection,
  listProviderConnections,
} from "@/lib/api/providers.api";
import {
  handleBffError,
  parseBoundedJson,
  requireConsoleApiAuth,
} from "@/lib/auth/bff";

const createConnectionSchema = z.object({
  name: z.string().min(1).max(120),
  provider: z.enum([
    "openai",
    "anthropic",
    "google",
    "nvidia",
    "openrouter",
    "groq",
    "together",
    "huggingface",
    "openai_compatible",
    "ollama",
    "azure_openai",
    "bedrock",
    "test",
  ]),
  auth_mode: z.enum(["env_managed", "byok"]).default("byok"),
  credentials: z.record(z.string(), z.string()).default({}),
  config: z.record(z.string(), z.unknown()).default({}),
});

export async function GET(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  try {
    const list = await listProviderConnections();
    return NextResponse.json(list, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}

export async function POST(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  try {
    const bodyRes = await parseBoundedJson(request);
    if (!bodyRes.ok) return bodyRes.response;
    const parsed = createConnectionSchema.safeParse(bodyRes.data);
    if (!parsed.success) {
      return NextResponse.json(
        {
          detail:
            parsed.error.issues[0]?.message ?? "Invalid provider connection payload.",
        },
        { status: 422 },
      );
    }
    const created = await createProviderConnection(parsed.data);
    return NextResponse.json(created, { status: 201 });
  } catch (err) {
    return handleBffError(err);
  }
}
