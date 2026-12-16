import { redirect } from "next/navigation";
import { isAuthenticatedSession } from "@/lib/auth/session";

export default async function RootPage() {
  const authed = await isAuthenticatedSession();
  redirect(authed ? "/overview" : "/login");
}
