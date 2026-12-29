import { NextResponse } from "next/server";
import { z } from "zod";
import { updateAgent } from "@/lib/api/agents.api";
import {
  handleBffError,
  parseBoundedJson,
  requireConsoleApiAuth,
  validateUuidParam,
} from "@/lib/auth/bff";

const updateAgentSchema = z.object({
  description: z.string().max(2000).nullable().optional(),
  model_provider: z
    .enum([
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
    ])
    .optional(),
  model_name: z.string().min(1).max(120).optional(),
  provider_connection_id: z.string().uuid().nullable().optional(),
  system_prompt: z.string().min(1).max(16000).optional(),
  configuration: z
    .object({
      temperature: z.number().min(0).max(2),
      max_tokens: z.number().int().min(1).max(16384),
      timeout_seconds: z.number().int().min(1).max(60),
      max_total_tokens: z.number().int().min(1).max(128000),
      test_behavior: z.string().nullable().optional(),
    })
    .optional(),
});

export async function PATCH(
  request: Request,
  context: { params: Promise<{ id: string }> },
): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  try {
    const { id } = await context.params;
    const uuidErr = validateUuidParam(id);
    if (uuidErr) return uuidErr;
    const bodyRes = await parseBoundedJson(request);
    if (!bodyRes.ok) return bodyRes.response;
    const parsed = updateAgentSchema.safeParse(bodyRes.data);
    if (!parsed.success) {
      return NextResponse.json(
        { detail: parsed.error.issues[0]?.message ?? "Invalid update payload." },
        { status: 422 },
      );
    }
    const updated = await updateAgent(id, parsed.data);
    return NextResponse.json(updated, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}
