// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { type NetworkCameraDetails } from "@/api/api.generated.ts";

export const getPtzProfileNames = (details: NetworkCameraDetails): string[] =>
  details.profiles.filter((p) => p.ptz_supported).map((p) => p.name);

export const getDefaultPtzProfile = (
  details: NetworkCameraDetails,
): string | undefined =>
  details.best_profile?.ptz_supported
    ? details.best_profile.name
    : getPtzProfileNames(details)[0];
