import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ViewportSvg } from "@/components/ViewportSvg";
import { makeSamplePreview, makeSampleScene } from "@/test/fixtures";
import type { LayerVisibility } from "@/types/api";

const ALL_LAYERS: LayerVisibility = {
  rooms: true,
  walls: true,
  wallAxes: true,
  segments: true,
  openings: true,
  dimensions: true,
  labels: true,
  vertices: true,
  grid: true,
  underlay: true,
  calibration: true,
  underlayOpacity: 0.45,
};

describe("ViewportSvg", () => {
  it("renders stable data-*-id attributes without double-inverting Y", () => {
    const scene = makeSampleScene();
    const onSelect = vi.fn();

    const { container } = render(
      <ViewportSvg
        sessionId="sess_1"
        scene={scene}
        preview={null}
        selected={null}
        onSelect={onSelect}
        layers={ALL_LAYERS}
        onToggleGrid={vi.fn()}
        fitSignal={0}
        pickingAnchorSegment={null}
        onPickAnchorVertex={vi.fn()}
        onCancelAnchorPick={vi.fn()}
      />,
    );

    const svg = container.querySelector("#scan2plan-svg-viewport");
    expect(svg).toHaveAttribute("data-coordinate-system", "svg_y_down");
    expect(container.querySelector('[data-room-id="room_salon"]')).toBeInTheDocument();
    expect(container.querySelector('[data-wall-id="wall_shared_001"]')).toBeInTheDocument();
    expect(container.querySelector('[data-segment-id="seg_s_south"]')).toBeInTheDocument();
    expect(container.querySelector('[data-opening-id="door_1"]')).toBeInTheDocument();
    expect(container.querySelector('[data-door-id="door_1"]')).toBeInTheDocument();
    expect(container.querySelector('[data-window-id="win_1"]')).toBeInTheDocument();
    expect(container.querySelector('[data-vertex-id="v1"]')).toBeInTheDocument();

    // Backend provides Y-down coords: v4 (y_m=3.0 -> y_svg=130) must be above v1 (y_m=0.0 -> y_svg=430)
    const v1 = container.querySelector('[data-vertex-id="v1"]');
    const v4 = container.querySelector('[data-vertex-id="v4"]');
    expect(Number(v4?.getAttribute("cy"))).toBeLessThan(Number(v1?.getAttribute("cy")));

    fireEvent.click(container.querySelector('[data-room-id="room_salon"]')!);
    expect(onSelect).toHaveBeenCalledWith({ kind: "room", id: "room_salon" });

    fireEvent.click(container.querySelector('[data-door-id="door_1"]')!);
    expect(onSelect).toHaveBeenCalledWith({ kind: "opening", id: "door_1" });

    expect(screen.getByText("Salon")).toBeInTheDocument();
  });

  it("supports anchor-pick mode on segment vertices", () => {
    const scene = makeSampleScene();
    const onPick = vi.fn();
    const seg = scene.segments[0]!;

    const { container } = render(
      <ViewportSvg
        sessionId="sess_1"
        scene={scene}
        preview={null}
        selected={{ kind: "segment", id: seg.id }}
        onSelect={vi.fn()}
        layers={ALL_LAYERS}
        onToggleGrid={vi.fn()}
        fitSignal={0}
        pickingAnchorSegment={seg}
        onPickAnchorVertex={onPick}
        onCancelAnchorPick={vi.fn()}
      />,
    );

    expect(screen.getByText(/Wskaż nieruchomy narożnik/)).toBeInTheDocument();
    fireEvent.click(container.querySelector(`[data-vertex-id="${seg.end_vertex_id}"]`)!);
    expect(onPick).toHaveBeenCalledWith(seg.end_vertex_id);
  });

  it("aligns proposed_scene overlay transform when preview bbox shifts (#3)", () => {
    const baseScene = makeSampleScene();
    const preview = makeSamplePreview(true);
    const shiftedProposed = {
      ...baseScene,
      transform: {
        ...baseScene.transform,
        min_x_m: -0.9659,
      },
    };
    const { container } = render(
      <ViewportSvg
        sessionId="sess_1"
        scene={baseScene}
        preview={{ ...preview, proposed_scene: shiftedProposed }}
        selected={null}
        onSelect={vi.fn()}
        layers={ALL_LAYERS}
        onToggleGrid={vi.fn()}
        fitSignal={0}
        pickingAnchorSegment={null}
        onPickAnchorVertex={vi.fn()}
        onCancelAnchorPick={vi.fn()}
      />,
    );
    const g = container.querySelector("#layer-preview-geometry");
    expect(g).toBeInTheDocument();
    // tx = (-0.9659 - 0) * 100 = -96.59
    expect(g?.getAttribute("transform")).toBe("translate(-96.5900 0.0000) scale(1.000000)");
  });

  it("skips raster <image> element for PDF underlay without render_image_path (#9)", () => {
    const scene = makeSampleScene();
    scene.underlay = {
      id: "u_pdf",
      source_format: "pdf",
      source_path: "plan.pdf",
      render_image_path: null,
      coordinate_space: "pdf_pt",
      width_units: 595,
      height_units: 842,
      calibrated: true,
      calibration_status: "unverified",
      anisotropy_suspected: false,
      svg_matrix: [1, 0, 0, -1, 0, 842],
      dxf_segments_svg: [],
      calibration_ref_a_svg: null,
      calibration_ref_b_svg: null,
      control_checks: [],
      archival_notice: "PODKŁAD ARCHIWALNY",
    };

    const { container } = render(
      <ViewportSvg
        sessionId="sess_1"
        scene={scene}
        preview={null}
        selected={null}
        onSelect={vi.fn()}
        layers={ALL_LAYERS}
        onToggleGrid={vi.fn()}
        fitSignal={0}
        pickingAnchorSegment={null}
        onPickAnchorVertex={vi.fn()}
        onCancelAnchorPick={vi.fn()}
      />,
    );
    expect(container.querySelector("#layer-underlay image")).not.toBeInTheDocument();
  });
});
