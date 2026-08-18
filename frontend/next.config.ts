import type { NextConfig } from "next";

// Menu photos are served from Azure Blob, so next/image needs the host
// allow-listed. Kept in an env var because the storage account differs per
// environment — hardcoding it would break the moment this leaves the test tier.
const imageHost = process.env.NEXT_PUBLIC_IMAGE_HOST;

const nextConfig: NextConfig = {
  images: {
    remotePatterns: imageHost
      ? [{ protocol: "https", hostname: imageHost, pathname: "/**" }]
      : [],
  },
};

export default nextConfig;
