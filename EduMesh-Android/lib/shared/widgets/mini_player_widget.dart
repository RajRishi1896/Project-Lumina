import 'package:flutter/material.dart';
import 'package:video_player/video_player.dart';
import '../../../core/constants/app_spacing.dart';
import '../../../core/navigation/lumina_transitions.dart';
import '../../../l10n/app_localizations.dart';
import 'mini_player_controller.dart';
import 'video_player_page.dart';

/// YouTube-style expandable mini-player overlay.
///
/// Two states:
/// - **Collapsed**: compact horizontal bar at the bottom with thumbnail,
///   title, play/pause, close, and thin progress bar.
/// - **Expanded**: larger floating panel with full video, seek bar, and
///   playback controls.
///
/// Supports drag-to-expand/collapse and tap-to-expand. Persisted via
/// [Overlay] so it survives page navigations.
class MiniPlayerWidget extends StatefulWidget {
  const MiniPlayerWidget({super.key});

  static void attach(BuildContext context) {
    final state = context.findAncestorStateOfType<_MiniPlayerOverlayState>();
    state?._attach();
  }

  @override
  State<MiniPlayerWidget> createState() => _MiniPlayerOverlayState();
}

class _MiniPlayerOverlayState extends State<MiniPlayerWidget> {
  OverlayEntry? _entry;
  final _ctrl = MiniPlayerController();

  void _attach() {
    if (!mounted || _entry != null) return;
    final entry = OverlayEntry(builder: _buildOverlay);
    _entry = entry;
    Overlay.of(context).insert(entry);
    _ctrl.setOverlayEntry(entry);
  }

  void _reopenFullscreen() {
    final session = _ctrl.takeForFullscreen();
    if (session == null) return;
    Navigator.push(
      context,
      luminaRoute(
        builder: (_) => VideoPlayerPage(
          title: session.title,
          videoUrl: session.videoUrl,
          subject: session.subject,
          existingController: session.controller,
          completion: session.completion,
          startInFullscreen: true,
        ),
      ),
    );
  }

  @override
  void dispose() {
    final entry = _entry;
    _entry = null;
    if (entry != null) {
      _ctrl.detachOverlayEntry(entry);
      entry.remove();
      entry.dispose();
    }
    super.dispose();
  }

  String _fmt(Duration d) {
    final h = d.inHours;
    final m = d.inMinutes.remainder(60);
    final s = d.inSeconds.remainder(60);
    if (h > 0) {
      return '$h:${m.toString().padLeft(2, '0')}:${s.toString().padLeft(2, '0')}';
    }
    return '$m:${s.toString().padLeft(2, '0')}';
  }

  Widget _buildOverlay(BuildContext context) {
    // Only structural mini-player changes rebuild the overlay. Position ticks
    // rebuild the tiny progress/play leaves below, never the VideoPlayer.
    return ListenableBuilder(
      listenable: _ctrl,
      builder: (context, _) {
        if (_ctrl.isQuizActive || !_ctrl.isActive) {
          return const SizedBox.shrink();
        }
        final vc = _ctrl.videoController;
        final cs = Theme.of(context).colorScheme;
        final l10n = AppLocalizations.of(context)!;
        final screen = MediaQuery.of(context).size;
        final isTablet = screen.width > 600;
        final animate = LuminaTransitions.enabled(context);
        final animDur =
            animate ? const Duration(milliseconds: 200) : Duration.zero;

        // Responsive dimensions
        final collapsedW = isTablet ? 260.0 : 200.0;
        final collapsedH = isTablet ? 80.0 : 72.0;
        final expandedW =
            isTablet ? screen.width * 0.55 : screen.width * 0.92;
        final expandedH =
            isTablet ? screen.height * 0.50 : screen.height * 0.45;

        final isExpanded = _ctrl.isExpanded;
        final width = isExpanded ? expandedW : collapsedW;
        final height = isExpanded ? expandedH : collapsedH;
        // ponytail: use screen height directly; Overlay fills the screen
        // so its constraints match MediaQuery. Positioned must be a
        // direct child of Stack (the Overlay) to work correctly.
        final top = isExpanded
            ? (screen.height - height) / 2
            : screen.height -
                height -
                kBottomNavigationBarHeight -
                AppSpacing.sm;
        final left = (screen.width - width) / 2;

        return Positioned(
          top: top,
          left: left,
          width: width,
          height: height,
          child: GestureDetector(
            onVerticalDragEnd: isExpanded
                ? (d) {
                    if (d.primaryVelocity != null &&
                        d.primaryVelocity! > 300) {
                      _ctrl.collapse();
                    }
                  }
                : (d) {
                    if (d.primaryVelocity != null &&
                        d.primaryVelocity! < -300) {
                      _ctrl.expand();
                    }
                  },
            onTap: isExpanded ? null : _reopenFullscreen,
            child: AnimatedContainer(
              duration: animDur,
              curve: Curves.easeOut,
              decoration: BoxDecoration(
                color: cs.surfaceContainerHighest,
                borderRadius: BorderRadius.circular(
                  isExpanded ? AppSpacing.radiusLg : AppSpacing.radiusMd,
                ),
                boxShadow: [
                  BoxShadow(
                    color: cs.shadow,
                    blurRadius: 12,
                    offset: const Offset(0, 4),
                  ),
                ],
              ),
              clipBehavior: Clip.antiAlias,
              child: Material(
                type: MaterialType.transparency,
                child: isExpanded
                    ? _buildExpanded(vc, cs, l10n)
                    : _buildCollapsed(vc, cs, l10n),
              ),
            ),
          ),
        );
      },
    );
  }

  Widget _buildCollapsed(
    VideoPlayerController? vc,
    ColorScheme cs,
    AppLocalizations l10n,
  ) {
    final tt = Theme.of(context).textTheme;

    return Semantics(
      label: l10n.semanticsCloseMiniPlayer,
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Expanded(
            child: Row(
              children: [
                // Thumbnail
                SizedBox(
                  width: 96,
                  child: _MiniVideoSurface(
                    controller: vc,
                    builder: (context, canShow, ar) => AspectRatio(
                      aspectRatio: ar,
                      child: canShow
                          ? VideoPlayer(vc!)
                          : Container(
                              color: cs.surfaceContainerHigh,
                              child: Icon(
                                Icons.play_circle_fill,
                                color: cs.onSurfaceVariant,
                                size: 28,
                              ),
                            ),
                    ),
                  ),
                ),
                // Title
                Expanded(
                  child: Padding(
                    padding: const EdgeInsets.symmetric(
                      horizontal: AppSpacing.sm,
                    ),
                    child: Text(
                      _ctrl.title,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: tt.labelMedium?.copyWith(
                        color: cs.onSurface,
                        fontWeight: AppSpacing.weightStrong,
                      ),
                    ),
                  ),
                ),
                // Play/Pause
                Semantics(
                  label: l10n.semanticsTogglePlay,
                  button: true,
                  child: GestureDetector(
                    onTap: () {
                      if (vc == null) return;
                      vc.value.isPlaying ? vc.pause() : vc.play();
                    },
                    child: Padding(
                      padding: const EdgeInsets.all(AppSpacing.sm),
                      child: _playPauseIcon(
                        vc,
                        cs,
                        playing: Icons.pause_rounded,
                        paused: Icons.play_arrow_rounded,
                        size: 24,
                      ),
                    ),
                  ),
                ),
                // Close
                Semantics(
                  label: l10n.semanticsCloseMiniPlayer,
                  button: true,
                  child: GestureDetector(
                    onTap: _ctrl.stop,
                    child: Padding(
                      padding: const EdgeInsets.all(AppSpacing.sm),
                      child: Icon(
                        Icons.close,
                        color: cs.onSurfaceVariant,
                        size: 20,
                      ),
                    ),
                  ),
                ),
              ],
            ),
          ),
          // Thin progress bar
          _buildCollapsedProgress(vc, cs),
        ],
      ),
    );
  }

  Widget _buildExpanded(
    VideoPlayerController? vc,
    ColorScheme cs,
    AppLocalizations l10n,
  ) {
    final tt = Theme.of(context).textTheme;

    return Column(
      children: [
        // Drag handle
        Padding(
          padding: const EdgeInsets.only(top: AppSpacing.sm),
          child: Container(
            width: 40,
            height: 4,
            decoration: BoxDecoration(
              color: cs.outlineVariant,
              borderRadius: BorderRadius.circular(AppSpacing.radiusFull),
            ),
          ),
        ),
        // Video
        Expanded(
          child: GestureDetector(
            onTap: _reopenFullscreen,
            child: _MiniVideoSurface(
              controller: vc,
              builder: (context, canShow, ar) => canShow
                  ? Center(
                      child: AspectRatio(
                        aspectRatio: ar,
                        child: VideoPlayer(vc!),
                      ),
                    )
                  : Center(
                      child: Icon(
                        Icons.play_circle_fill,
                        color: cs.onSurfaceVariant,
                        size: 48,
                      ),
                    ),
            ),
          ),
        ),
        // Title + Close
        Padding(
          padding: const EdgeInsets.symmetric(
            horizontal: AppSpacing.md,
            vertical: AppSpacing.xs,
          ),
          child: Row(
            children: [
              Expanded(
                child: Text(
                  _ctrl.title,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: tt.bodyMedium?.copyWith(
                    color: cs.onSurface,
                    fontWeight: AppSpacing.weightStrong,
                  ),
                ),
              ),
              Semantics(
                label: l10n.semanticsCloseMiniPlayer,
                button: true,
                child: GestureDetector(
                  onTap: _ctrl.stop,
                  child: Padding(
                    padding: const EdgeInsets.all(AppSpacing.xs),
                    child: Icon(
                      Icons.close,
                      color: cs.onSurfaceVariant,
                      size: 20,
                    ),
                  ),
                ),
              ),
            ],
          ),
        ),
        // Seek bar
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: AppSpacing.md),
          child: _buildExpandedSlider(vc, cs),
        ),
        // Controls row
        Padding(
          padding: const EdgeInsets.only(
            left: AppSpacing.sm,
            right: AppSpacing.sm,
            bottom: AppSpacing.sm,
          ),
          child: Row(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              _controlButton(
                icon: Icons.replay_10,
                label: l10n.tooltipRewind10,
                cs: cs,
                onTap: () {
                  if (vc == null) return;
                  final newPos =
                      vc.value.position - const Duration(seconds: 10);
                  vc.seekTo(
                      newPos.isNegative ? Duration.zero : newPos);
                },
              ),
              _controlButton(
                child: _playPauseIcon(
                  vc,
                  cs,
                  playing: Icons.pause_circle_filled,
                  paused: Icons.play_circle_filled,
                  size: 40,
                ),
                label: l10n.semanticsTogglePlay,
                cs: cs,
                onTap: () {
                  if (vc == null) return;
                  vc.value.isPlaying ? vc.pause() : vc.play();
                },
              ),
              _controlButton(
                icon: Icons.forward_10,
                label: l10n.tooltipForward10,
                cs: cs,
                onTap: () {
                  if (vc == null) return;
                  final newPos =
                      vc.value.position + const Duration(seconds: 10);
                  if (newPos < vc.value.duration) vc.seekTo(newPos);
                },
              ),
              const SizedBox(width: AppSpacing.sm),
              _buildExpandedTime(vc, tt, cs),
              const Spacer(),
              _controlButton(
                icon: Icons.fullscreen,
                label: l10n.tooltipFullscreen,
                cs: cs,
                onTap: _reopenFullscreen,
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _playPauseIcon(
    VideoPlayerController? vc,
    ColorScheme cs, {
    required IconData playing,
    required IconData paused,
    required double size,
  }) {
    if (vc == null) return Icon(paused, color: cs.onSurface, size: size);
    return ValueListenableBuilder<VideoPlayerValue>(
      valueListenable: vc,
      builder: (_, value, __) => Icon(
        value.isPlaying ? playing : paused,
        color: cs.onSurface,
        size: size,
      ),
    );
  }

  Widget _buildCollapsedProgress(VideoPlayerController? vc, ColorScheme cs) {
    if (vc == null) {
      return LinearProgressIndicator(
        value: 0,
        minHeight: 2,
        backgroundColor: cs.outlineVariant,
        valueColor: AlwaysStoppedAnimation<Color>(cs.primary),
      );
    }
    return ValueListenableBuilder<VideoPlayerValue>(
      valueListenable: vc,
      builder: (_, value, __) {
        final durMs = value.duration.inMilliseconds;
        final progress = durMs > 0
            ? (value.position.inMilliseconds / durMs).clamp(0.0, 1.0)
            : 0.0;
        return LinearProgressIndicator(
          value: progress,
          minHeight: 2,
          backgroundColor: cs.outlineVariant,
          valueColor: AlwaysStoppedAnimation<Color>(cs.primary),
        );
      },
    );
  }

  Widget _buildExpandedSlider(VideoPlayerController? vc, ColorScheme cs) {
    Widget buildSlider(Duration position, Duration duration) {
      final durMs = duration.inMilliseconds;
      return SliderTheme(
        data: SliderTheme.of(context).copyWith(
          trackHeight: 2,
          thumbShape: const RoundSliderThumbShape(enabledThumbRadius: 5),
          overlayShape: const RoundSliderOverlayShape(overlayRadius: 12),
          activeTrackColor: cs.primary,
          inactiveTrackColor: cs.outlineVariant,
          thumbColor: cs.primary,
        ),
        child: Slider(
          value: durMs > 0
              ? position.inMilliseconds
                  .toDouble()
                  .clamp(0.0, durMs.toDouble())
              : 0.0,
          max: durMs > 0 ? durMs.toDouble() : 1.0,
          onChanged: vc == null
              ? null
              : (val) => vc.seekTo(Duration(milliseconds: val.toInt())),
        ),
      );
    }

    if (vc == null) return buildSlider(Duration.zero, Duration.zero);
    return ValueListenableBuilder<VideoPlayerValue>(
      valueListenable: vc,
      builder: (_, value, __) => buildSlider(value.position, value.duration),
    );
  }

  Widget _buildExpandedTime(
    VideoPlayerController? vc,
    TextTheme tt,
    ColorScheme cs,
  ) {
    final style = tt.labelSmall?.copyWith(color: cs.onSurfaceVariant);
    if (vc == null) {
      return Text('${_fmt(Duration.zero)} / ${_fmt(Duration.zero)}',
          style: style);
    }
    return ValueListenableBuilder<VideoPlayerValue>(
      valueListenable: vc,
      builder: (_, value, __) => Text(
        '${_fmt(value.position)} / ${_fmt(value.duration)}',
        style: style,
      ),
    );
  }

  Widget _controlButton({
    IconData? icon,
    Widget? child,
    required String label,
    required ColorScheme cs,
    required VoidCallback onTap,
    double size = 28,
  }) {
    return Semantics(
      label: label,
      button: true,
      child: GestureDetector(
        onTap: onTap,
        child: Padding(
          padding: const EdgeInsets.all(AppSpacing.sm),
          child: child ?? Icon(icon, color: cs.onSurface, size: size),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    WidgetsBinding.instance.addPostFrameCallback((_) => _attach());
    return const SizedBox.shrink();
  }
}

/// Rebuilds only when a video's showable state or aspect ratio changes, not on
/// position ticks. Keeps the overlay from rebuilding the surface every tick.
class _MiniVideoSurface extends StatefulWidget {
  const _MiniVideoSurface({required this.controller, required this.builder});

  final VideoPlayerController? controller;
  final Widget Function(
    BuildContext context,
    bool canShow,
    double aspectRatio,
  ) builder;

  @override
  State<_MiniVideoSurface> createState() => _MiniVideoSurfaceState();
}

class _MiniVideoSurfaceState extends State<_MiniVideoSurface> {
  bool _canShow = false;
  double _aspectRatio = 16 / 9;

  @override
  void initState() {
    super.initState();
    widget.controller?.addListener(_onControllerChanged);
    final value = _read();
    _canShow = value.canShow;
    _aspectRatio = value.aspectRatio;
  }

  @override
  void didUpdateWidget(covariant _MiniVideoSurface oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (identical(oldWidget.controller, widget.controller)) return;
    oldWidget.controller?.removeListener(_onControllerChanged);
    widget.controller?.addListener(_onControllerChanged);
    final value = _read();
    _canShow = value.canShow;
    _aspectRatio = value.aspectRatio;
  }

  @override
  void dispose() {
    widget.controller?.removeListener(_onControllerChanged);
    super.dispose();
  }

  ({bool canShow, double aspectRatio}) _read() {
    try {
      final vc = widget.controller;
      if (vc == null) return (canShow: false, aspectRatio: 16 / 9);
      final value = vc.value;
      final canShow = value.isInitialized && !value.hasError;
      final raw = value.aspectRatio;
      return (
        canShow: canShow,
        aspectRatio: canShow && raw > 0 && raw.isFinite ? raw : 16 / 9,
      );
    } catch (_) {
      return (canShow: false, aspectRatio: 16 / 9);
    }
  }

  void _onControllerChanged() {
    final value = _read();
    if (!mounted ||
        (value.canShow == _canShow && value.aspectRatio == _aspectRatio)) {
      return;
    }
    setState(() {
      _canShow = value.canShow;
      _aspectRatio = value.aspectRatio;
    });
  }

  @override
  Widget build(BuildContext context) =>
      widget.builder(context, _canShow, _aspectRatio);
}
