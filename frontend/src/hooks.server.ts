import type { HandleFetch } from "@sveltejs/kit";
import { env as privateEnv } from "$env/dynamic/private";
import { env as publicEnv } from "$env/dynamic/public";
import { rewriteSsrApiUrl } from "./lib/config";

export const handleFetch: HandleFetch = async ({ event, request, fetch }) => {
  const rewrittenUrl = rewriteSsrApiUrl({
    requestUrl: request.url,
    eventOrigin: event.url.origin,
    internalApiUrl: privateEnv.INTERNAL_API_URL,
    publicApiUrl: publicEnv.PUBLIC_API_URL,
    publicBaseUrl: publicEnv.PUBLIC_BASE_URL
  });

  if (rewrittenUrl) {
    request = new Request(rewrittenUrl, request);
  }

  return fetch(request);
};
