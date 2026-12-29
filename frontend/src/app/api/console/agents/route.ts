import { NextResponse } from "next/server";
import { z } from "zod";
import { createAgent } from "@/lib/api/agents.api";
import {
  handleBffError,
  parseBoundedJson,
  requireConsoleApiAuth,
} from "@/lib/auth/bff";

const createAgentSchema = z.object({
  name: z.string().min(1).max(120),
  description: z.string().max(2000).nullable().optional(),
  model_provider: z.enum([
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
  model_name: z.string().min(1).max(120),
  provider_connection_id: z.string().uuid().nullable().optional(),
  system_prompt: z.string().min(1).max(16000),
  configuration: z
    .object({
      temperature: z.number().min(0).max(2).default(0),
      max_tokens: z.number().int().min(1).max(16384).default(512),
      timeout_seconds: z.number().int().min(1).max(60).default(30),
      max_total_tokens: z.number().int().min(1).max(128000).default(4096),
      test_behavior: z.string().nullable().optional(),
    })
    .optional(),
});

export async function POST(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  try {
    const bodyRes = await parseBoundedJson(request);
    if (!bodyRes.ok) return bodyRes.response;
    const parsed = createAgentSchema.safeParse(bodyRes.data);
    if (!parsed.success) {
      return NextResponse.json(
        { detail: parsed.error.issues[0]?.message ?? "Invalid agent payload." },
        { status: 422 },
      );
    }
    const created = await createAgent(parsed.data);
    return NextResponse.json(created, { status: 201 });
  } catch (err) {
    return handleBffError(err);
  }
}
