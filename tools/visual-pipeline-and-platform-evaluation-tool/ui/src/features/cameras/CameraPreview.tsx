// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from "react";
import {
  type CameraPreview as CameraPreviewInfo,
  useStartCameraPreviewMutation,
  useStopCameraPreviewMutation,
} from "@/api/api.generated.ts";
import WebRTCVideoPlayer from "@/features/webrtc/WebRTCVideoPlayer.tsx";
import { getErrorMessage } from "@/lib/apiUtils";

// Failed starts caused by the server (not by the camera configuration) are retried.
const RETRY_DELAY_MS = 5000;

type CameraPreviewProps = {
  cameraId: string;
  // Previewed if it is H.264; otherwise the backend picks another H.264 profile.
  profile?: string;
};

const isRetryable = (error: unknown) => {
  const status =
    typeof error === "object" && error !== null && "status" in error
      ? (error as { status: unknown }).status
      : undefined;
  return typeof status !== "number" || status >= 500;
};

/**
 * Live preview of a network camera. The backend relay runs only while this
 * component is mounted: its lease is renewed periodically and the preview is
 * stopped on unmount.
 */
export const CameraPreview = ({ cameraId, profile }: CameraPreviewProps) => {
  const [startPreview] = useStartCameraPreviewMutation();
  const [stopPreview] = useStopCameraPreviewMutation();
  const [preview, setPreview] = useState<CameraPreviewInfo | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const renew = async () => {
      try {
        const result = await startPreview({
          cameraId,
          cameraPreviewRequest: { profile },
        }).unwrap();
        if (cancelled) return;
        setPreview(result);
        setError(null);
        timer = setTimeout(renew, (result.lease_s * 1000) / 3);
      } catch (err) {
        if (cancelled) return;
        setPreview(null);
        setError(
          getErrorMessage(
            typeof err === "object" && err !== null && "data" in err
              ? err.data
              : err,
            "Failed to start the camera preview",
          ),
        );
        if (isRetryable(err)) {
          timer = setTimeout(renew, RETRY_DELAY_MS);
        }
      }
    };
    void renew();

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [cameraId, profile, startPreview]);

  // Stopped only when the preview is closed; a profile change restarts the relay instead.
  useEffect(
    () => () => {
      void stopPreview({ cameraId });
    },
    [cameraId, stopPreview],
  );

  return (
    <div className="space-y-1">
      <div className="relative aspect-video w-full overflow-hidden bg-black">
        {preview && (
          <WebRTCVideoPlayer
            key={preview.stream_name}
            streamUrl={preview.stream_name}
          />
        )}
        {(error || !preview) && (
          <div className="absolute inset-0 flex items-center justify-center p-4 text-center text-sm text-white/80">
            {error ?? "Starting preview..."}
          </div>
        )}
      </div>
      {preview && profile && preview.profile !== profile && (
        <p className="text-muted-foreground text-xs">
          Previewing the H.264 profile {preview.profile}
        </p>
      )}
    </div>
  );
};
