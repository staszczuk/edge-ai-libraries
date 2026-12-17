// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useRef, useState } from "react";
import {
  ArrowDown,
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  RefreshCw,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  type NetworkCameraDetails,
  type PtzLimits,
  type PtzPosition,
  type PtzTranslation,
  useCameraPtzAbsoluteMoveMutation,
  useCameraPtzRelativeMoveMutation,
  useGetCameraPtzStatusQuery,
} from "@/api/api.generated.ts";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog.tsx";
import { Button } from "@/components/ui/button.tsx";
import { Input } from "@/components/ui/input.tsx";
import { Field, FieldLabel } from "@/components/ui/field.tsx";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select.tsx";
import { getErrorMessage, handleApiError } from "@/lib/apiUtils";
import { CameraPreview } from "@/features/cameras/CameraPreview.tsx";
import {
  getDefaultPtzProfile,
  getPtzProfileNames,
} from "@/features/cameras/ptzProfiles.ts";

// ONVIF moves return before the camera stops, so the status is read again afterwards.
const STATUS_REFRESH_DELAY_MS = 1000;
const DEFAULT_STEP = 0.1;

type Axis = keyof PtzPosition;

// ONVIF generic spaces; used until the camera reports the limits of its PTZ configuration.
const GENERIC_LIMITS: PtzLimits = {
  pan: { min: -1, max: 1 },
  tilt: { min: -1, max: 1 },
  zoom: { min: 0, max: 1 },
};
const AXES = Object.keys(GENERIC_LIMITS) as Axis[];
// Limits reported by cameras are rounded (e.g. 0.49995); the backend moves positions this close
// to a limit onto it.
const LIMIT_TOLERANCE = 1e-3;

const isWithin = (value: number, { min, max }: PtzLimits[Axis]) =>
  value >= min - LIMIT_TOLERANCE && value <= max + LIMIT_TOLERANCE;

const formatValue = (value: number) => value.toFixed(2);
const formatLimit = (value: number) => String(Number(value.toFixed(3)));

type CameraPtzDialogProps = {
  cameraId: string;
  cameraName: string;
  details: NetworkCameraDetails;
};

export const CameraPtzDialog = ({
  cameraId,
  cameraName,
  details,
}: CameraPtzDialogProps) => {
  const profileNames = getPtzProfileNames(details);
  const [open, setOpen] = useState(false);
  const [profile, setProfile] = useState(getDefaultPtzProfile(details));
  const [step, setStep] = useState(String(DEFAULT_STEP));
  // Absolute-move fields show the current position until the user edits them.
  const [targetEdits, setTargetEdits] = useState<Partial<Record<Axis, string>>>(
    {},
  );
  const refreshTimer = useRef<ReturnType<typeof setTimeout>>(undefined);
  // Moves can complete after the dialog is closed, when the status query is skipped and cannot
  // be refetched.
  const isOpenRef = useRef(false);

  const {
    data: status,
    error: statusError,
    isFetching: isStatusFetching,
    refetch: refetchStatus,
  } = useGetCameraPtzStatusQuery({ cameraId, profile }, { skip: !open });
  const [relativeMove, { isLoading: isRelativeMoving }] =
    useCameraPtzRelativeMoveMutation();
  const [absoluteMove, { isLoading: isAbsoluteMoving }] =
    useCameraPtzAbsoluteMoveMutation();
  const isMoving = isRelativeMoving || isAbsoluteMoving;

  useEffect(
    () => () => {
      isOpenRef.current = false;
      clearTimeout(refreshTimer.current);
    },
    [],
  );

  const scheduleStatusRefresh = () => {
    clearTimeout(refreshTimer.current);
    if (!isOpenRef.current) return;
    refreshTimer.current = setTimeout(() => {
      if (isOpenRef.current) {
        void refetchStatus();
      }
    }, STATUS_REFRESH_DELAY_MS);
  };

  const stepValue = Number(step);
  const isStepValid = step.trim() !== "" && stepValue > 0 && stepValue <= 1;
  const limits = status?.limits ?? GENERIC_LIMITS;

  const moveBy = async (translation: PtzTranslation) => {
    try {
      await relativeMove({
        cameraId,
        ptzRelativeMoveRequest: { profile, translation },
      }).unwrap();
      scheduleStatusRefresh();
    } catch (error) {
      handleApiError(error, "PTZ move failed");
    }
  };

  const target = status
    ? (Object.fromEntries(
        AXES.map((axis) => [
          axis,
          targetEdits[axis] ?? formatValue(status.position[axis]),
        ]),
      ) as Record<Axis, string>)
    : null;
  const targetPosition = target
    ? (Object.fromEntries(
        AXES.map((axis) => [axis, Number(target[axis])]),
      ) as PtzPosition)
    : null;
  const isTargetValid =
    target !== null &&
    targetPosition !== null &&
    AXES.every(
      (axis) =>
        target[axis].trim() !== "" &&
        isWithin(targetPosition[axis], limits[axis]),
    );

  const moveTo = async () => {
    if (!targetPosition || !isTargetValid) return;
    try {
      await absoluteMove({
        cameraId,
        ptzAbsoluteMoveRequest: { profile, position: targetPosition },
      }).unwrap();
      setTargetEdits({});
      scheduleStatusRefresh();
    } catch (error) {
      handleApiError(error, "PTZ move failed");
    }
  };

  const handleOpenChange = (newOpen: boolean) => {
    isOpenRef.current = newOpen;
    setOpen(newOpen);
    if (!newOpen) {
      clearTimeout(refreshTimer.current);
      setTargetEdits({});
    }
  };

  const handleProfileChange = (value: string) => {
    setProfile(value);
    setTargetEdits({});
  };

  const relativeButtons: {
    label: string;
    icon: typeof ArrowUp;
    translation: PtzTranslation;
    className: string;
  }[] = [
    {
      label: "Tilt up",
      icon: ArrowUp,
      translation: { tilt: stepValue },
      className: "col-start-2 row-start-1",
    },
    {
      label: "Pan left",
      icon: ArrowLeft,
      translation: { pan: -stepValue },
      className: "col-start-1 row-start-2",
    },
    {
      label: "Pan right",
      icon: ArrowRight,
      translation: { pan: stepValue },
      className: "col-start-3 row-start-2",
    },
    {
      label: "Tilt down",
      icon: ArrowDown,
      translation: { tilt: -stepValue },
      className: "col-start-2 row-start-3",
    },
  ];

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogTrigger asChild>
        <Button size="sm" variant="outline">
          PTZ
        </Button>
      </DialogTrigger>
      <DialogContent className="max-h-[95vh] overflow-y-auto sm:max-w-[min(95vw,76rem)]">
        <DialogHeader>
          <DialogTitle>PTZ Control</DialogTitle>
          <DialogDescription>Pan, tilt and zoom {cameraName}</DialogDescription>
        </DialogHeader>

        <div className="grid gap-6 py-2 md:grid-cols-[minmax(0,1fr)_24rem]">
          <div className="min-w-0">
            <CameraPreview cameraId={cameraId} profile={profile} />
          </div>

          <div className="space-y-5">
            {profileNames.length > 1 && (
              <Field>
                <FieldLabel htmlFor="ptz-profile">Profile</FieldLabel>
                <Select value={profile} onValueChange={handleProfileChange}>
                  <SelectTrigger id="ptz-profile">
                    <SelectValue placeholder="Select profile" />
                  </SelectTrigger>
                  <SelectContent>
                    {profileNames.map((name) => (
                      <SelectItem key={name} value={name}>
                        {name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
            )}

            <section className="space-y-2">
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-medium">Current position</h3>
                <Button
                  size="icon-sm"
                  variant="ghost"
                  aria-label="Refresh position"
                  onClick={() => void refetchStatus()}
                  disabled={isStatusFetching}
                >
                  <RefreshCw
                    className={isStatusFetching ? "animate-spin" : ""}
                  />
                </Button>
              </div>
              {statusError ? (
                <p className="text-destructive text-sm">
                  {getErrorMessage(
                    "data" in statusError ? statusError.data : statusError,
                    "Failed to read PTZ status",
                  )}
                </p>
              ) : status ? (
                <div className="grid grid-cols-3 gap-2 text-sm">
                  {AXES.map((axis) => (
                    <div key={axis} className="bg-muted px-3 py-2">
                      <div className="text-muted-foreground capitalize">
                        {axis}
                      </div>
                      <div className="font-mono" data-testid={`ptz-${axis}`}>
                        {formatValue(status.position[axis])}
                      </div>
                    </div>
                  ))}
                  <p className="text-muted-foreground col-span-3 text-xs">
                    Pan/tilt: {status.pan_tilt_move_status ?? "unknown"} · Zoom:{" "}
                    {status.zoom_move_status ?? "unknown"}
                    {status.error ? ` · ${status.error}` : ""}
                  </p>
                </div>
              ) : (
                <p className="text-muted-foreground text-sm">Loading...</p>
              )}
            </section>

            <section className="space-y-2">
              <h3 className="text-sm font-medium">Relative move</h3>
              <div className="flex items-center gap-6">
                <div className="grid grid-cols-3 grid-rows-3 gap-1">
                  {relativeButtons.map(
                    ({ label, icon: Icon, translation, className }) => (
                      <Button
                        key={label}
                        size="icon"
                        variant="outline"
                        aria-label={label}
                        title={label}
                        className={className}
                        disabled={isMoving || !isStepValid}
                        onClick={() => void moveBy(translation)}
                      >
                        <Icon />
                      </Button>
                    ),
                  )}
                </div>
                <div className="flex flex-col gap-1">
                  <Button
                    size="icon"
                    variant="outline"
                    aria-label="Zoom in"
                    title="Zoom in"
                    disabled={isMoving || !isStepValid}
                    onClick={() => void moveBy({ zoom: stepValue })}
                  >
                    <ZoomIn />
                  </Button>
                  <Button
                    size="icon"
                    variant="outline"
                    aria-label="Zoom out"
                    title="Zoom out"
                    disabled={isMoving || !isStepValid}
                    onClick={() => void moveBy({ zoom: -stepValue })}
                  >
                    <ZoomOut />
                  </Button>
                </div>
                <Field className="w-28">
                  <FieldLabel htmlFor="ptz-step">Step</FieldLabel>
                  <Input
                    id="ptz-step"
                    type="number"
                    min={0.01}
                    max={1}
                    step={0.01}
                    value={step}
                    aria-invalid={!isStepValid}
                    onChange={(e) => setStep(e.target.value)}
                  />
                </Field>
              </div>
            </section>

            <section className="space-y-2">
              <h3 className="text-sm font-medium">Absolute move</h3>
              <form
                className="flex items-end gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  void moveTo();
                }}
              >
                {AXES.map((axis) => (
                  <Field key={axis}>
                    <FieldLabel
                      htmlFor={`ptz-target-${axis}`}
                      className="whitespace-nowrap"
                    >
                      <span className="capitalize">{axis}</span>
                      <span className="text-muted-foreground text-xs font-normal">
                        {formatLimit(limits[axis].min)} to{" "}
                        {formatLimit(limits[axis].max)}
                      </span>
                    </FieldLabel>
                    <Input
                      id={`ptz-target-${axis}`}
                      type="number"
                      min={formatLimit(limits[axis].min)}
                      max={formatLimit(limits[axis].max)}
                      step={0.01}
                      value={target?.[axis] ?? ""}
                      disabled={target === null}
                      onChange={(e) =>
                        setTargetEdits((current) => ({
                          ...current,
                          [axis]: e.target.value,
                        }))
                      }
                    />
                  </Field>
                ))}
                <Button type="submit" disabled={isMoving || !isTargetValid}>
                  Move
                </Button>
              </form>
            </section>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
};
