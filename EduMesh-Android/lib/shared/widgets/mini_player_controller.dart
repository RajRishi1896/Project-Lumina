import 'dart:async';

import 'package:flutter/material.dart';
import 'package:video_player/video_player.dart';

class VideoCompletionSignal {
  VideoCompletionSignal(this._callback);

  final VoidCallback _callback;
  bool _fired = false;

  void fire() {
    if (_fired) return;
    _fired = true;
    _callback();
  }
}

class MiniPlayerSession {
  const MiniPlayerSession({
    required this.title,
    required this.videoUrl,
    required this.subject,
    required this.controller,
    required this.completion,
  });

  final String title;
  final String videoUrl;
  final String subject;
  final VideoPlayerController controller;
  final VideoCompletionSignal? completion;
}

/// A singleton controller that manages the picture-in-picture mini-player overlay.
///
/// Holds a reference to the active [VideoPlayerController] so it can be
/// transferred between the full-screen [VideoPlayerPage] and the floating
/// mini-player without re-initialising the video stream.
///
/// Uses an [OverlayEntry] so the mini-player renders above all pushed pages.
class MiniPlayerController extends ChangeNotifier {
  static final MiniPlayerController _instance = MiniPlayerController._internal();
  factory MiniPlayerController() => _instance;
  MiniPlayerController._internal();

  VideoPlayerController? _videoController;
  String _title = '';
  String _videoUrl = '';
  String _subject = '';
  bool _active = false;
  bool _expanded = false;
  bool _quizActive = false;
  OverlayEntry? _overlayEntry;
  VideoCompletionSignal? _completion;

  bool get isActive => _active;
  bool get isExpanded => _expanded;
  bool get isQuizActive => _quizActive;
  String get title => _title;
  String get videoUrl => _videoUrl;
  String get subject => _subject;
  VideoPlayerController? get videoController => _videoController;
  VideoCompletionSignal? get completion => _completion;

  /// Activates the mini-player with the given parameters.
  void start(
    String title,
    String videoUrl,
    VideoPlayerController videoController, {
    String? subject,
    OverlayEntry? overlayEntry,
    VoidCallback? onEnded,
    VideoCompletionSignal? completion,
  }) {
    if (_videoController != null) {
      _videoController!.removeListener(_onVideoEnded);
      if (!identical(_videoController, videoController)) {
        _videoController!.dispose();
      }
    }
    final sameController = identical(_videoController, videoController);
    _title = title;
    _videoUrl = videoUrl;
    _subject = subject ?? '';
    _videoController = videoController;
    if (!sameController || onEnded != null || completion != null) {
      _completion = completion ??
          (onEnded == null ? null : VideoCompletionSignal(onEnded));
    }
    videoController.addListener(_onVideoEnded);
    _active = true;
    _expanded = false;
    _overlayEntry = overlayEntry;
    notifyListeners();
  }

  /// Stops playback, disposes the controller, and hides the overlay.
  void stop() {
    _stop(deferVideoDispose: false);
  }

  /// Transfers playback to a fullscreen page without disposing its controller.
  MiniPlayerSession? takeForFullscreen() {
    final controller = _videoController;
    if (!_active || controller == null) return null;
    controller.removeListener(_onVideoEnded);
    final session = MiniPlayerSession(
      title: _title,
      videoUrl: _videoUrl,
      subject: _subject,
      controller: controller,
      completion: _completion,
    );
    _videoController = null;
    _completion = null;
    _active = false;
    _expanded = false;
    _overlayEntry = null;
    notifyListeners();
    return session;
  }

  void _stop({required bool deferVideoDispose}) {
    final videoController = _videoController;
    _videoController?.removeListener(_onVideoEnded);
    if (!deferVideoDispose) videoController?.dispose();
    _videoController = null;
    _completion = null;
    _active = false;
    _expanded = false;
    // The widget owns removal; listeners hide this entry when playback stops.
    _overlayEntry = null;
    notifyListeners();
    if (deferVideoDispose && videoController != null) {
      scheduleMicrotask(() => videoController.dispose());
    }
  }

  /// Expands the mini-player to the larger panel view.
  void expand() {
    if (_expanded) return;
    _expanded = true;
    _overlayEntry?.markNeedsBuild();
    notifyListeners();
  }

  /// Collapses the mini-player back to the compact bar.
  void collapse() {
    if (!_expanded) return;
    _expanded = false;
    _overlayEntry?.markNeedsBuild();
    notifyListeners();
  }

  /// Toggles between collapsed and expanded states.
  void toggleExpanded() => _expanded ? collapse() : expand();

  /// Records the overlay entry inserted by its owning widget.
  void setOverlayEntry(OverlayEntry? entry) {
    _overlayEntry = entry;
  }

  /// Clears [entry] only if it is still the controller's current overlay.
  void detachOverlayEntry(OverlayEntry entry) {
    if (identical(_overlayEntry, entry)) _overlayEntry = null;
  }

  void _onVideoEnded() {
    final vc = _videoController;
    if (vc != null && vc.value.isCompleted) {
      try {
        _completion?.fire();
      } finally {
        if (identical(_videoController, vc)) {
          _stop(deferVideoDispose: true);
        }
      }
    }
  }

  void setQuizActive(bool value) {
    if (_quizActive == value) return;
    _quizActive = value;
    final vc = _videoController;
    if (vc == null || !vc.value.isInitialized) return;
    if (value) {
      vc.pause();
    } else if (!vc.value.isCompleted) {
      unawaited(vc.play());
    }
    _overlayEntry?.markNeedsBuild();
    notifyListeners();
  }

  @override
  void dispose() {
    stop();
    super.dispose();
  }
}
