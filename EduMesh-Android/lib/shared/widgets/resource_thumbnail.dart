import 'dart:collection';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_screenutil/flutter_screenutil.dart';
import 'package:edumesh_android/l10n/app_localizations.dart';
import '../../core/constants/app_spacing.dart';
import '../../core/constants/lumina_colors.dart';
import '../../core/models/resource_model.dart';
import '../../core/network/api_client.dart';
import '../../core/utils/file_utils.dart';

/// Bounded in-memory cache for thumbnail bytes, shared by every feed card.
///
/// List items are disposed when they scroll off-screen. Without this cache
/// each remount re-downloads and re-decodes the same image; concurrent cards
/// for one resource also share a single in-flight request.
class _ThumbnailCache {
  static const int _maxEntries = 64;
  static final LinkedHashMap<String, Uint8List> _bytes = LinkedHashMap();
  static final Map<String, Future<Uint8List?>> _inFlight = {};

  static Uint8List? peek(String id) {
    final bytes = _bytes.remove(id);
    if (bytes == null) return null;
    _bytes[id] = bytes;
    return bytes;
  }

  static Future<Uint8List?> load(String id) {
    final cached = peek(id);
    if (cached != null) return Future.value(cached);
    final pending = _inFlight[id];
    if (pending != null) return pending;
    final future = _fetch(id).whenComplete(() {
      _inFlight.remove(id);
    });
    _inFlight[id] = future;
    return future;
  }

  static Future<Uint8List?> _fetch(String id) async {
    try {
      final resp = await ApiClient.getBinary('/api/thumbnail/$id')
          .timeout(const Duration(seconds: 8));
      final bytes = resp.data;
      if (bytes == null || bytes.isEmpty) return null;
      _bytes.remove(id);
      _bytes[id] = bytes;
      while (_bytes.length > _maxEntries) {
        _bytes.remove(_bytes.keys.first);
      }
      return bytes;
    } catch (_) {
      return null;
    }
  }
}

/// A thumbnail image for a [ResourceModel].
///
/// Fetches the thumbnail bytes from the server via `/api/thumbnail/{id}`
/// through the pinned-CA Dio client, and falls back to a coloured icon
/// (or a "WIKI" label for kiwix resources) when the image is unavailable.
class ResourceThumbnail extends StatefulWidget {
  /// The resource whose thumbnail should be displayed.
  final ResourceModel resource;

  /// The width and height of the thumbnail widget.
  final double size;

  const ResourceThumbnail({super.key, required this.resource, this.size = 56});

  /// A thumbnail for a bare resource id/title/type pair, without a full
  /// [ResourceModel]: used by [ResourceCard]. Not const because it builds
  /// a non-const [ResourceModel] internally.
  ResourceThumbnail.forCard({
    super.key,
    required String id,
    required String title,
    required ResourceType type,
    this.size = 80,
  }) : resource = ResourceModel(id: id, title: title, type: type, subject: '', grade: '');

  @override
  State<ResourceThumbnail> createState() => _ResourceThumbnailState();
}

class _ResourceThumbnailState extends State<ResourceThumbnail> {
  ResourceModel get resource => widget.resource;
  double get size => widget.size;

  Uint8List? _bytes;
  int _loadGeneration = 0;

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void didUpdateWidget(covariant ResourceThumbnail oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.resource.id != widget.resource.id) _load();
  }

  /// Uses cached bytes synchronously on a cache hit so a remounted card paints
  /// immediately; on a miss the static fallback stays visible until bytes land.
  void _load() {
    final id = resource.id;
    final generation = ++_loadGeneration;
    _bytes = id.isEmpty ? null : _ThumbnailCache.peek(id);
    if (id.isEmpty || _bytes != null) return;
    _ThumbnailCache.load(id).then((bytes) {
      if (!mounted || generation != _loadGeneration) return;
      if (bytes == null || bytes.isEmpty) return;
      setState(() => _bytes = bytes);
    });
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return ClipRRect(
      borderRadius: BorderRadius.circular(8.r),
      child: SizedBox(
        width: size.w,
        height: size.h,
        child: _buildContent(context, cs),
      ),
    );
  }

  Widget _buildContent(BuildContext context, ColorScheme cs) {
    final bytes = _bytes;
    if (bytes != null) {
      return Image.memory(
        bytes,
        fit: BoxFit.cover,
        semanticLabel: resource.title,
        cacheWidth: (size * MediaQuery.of(context).devicePixelRatio).round(),
        cacheHeight: (size * MediaQuery.of(context).devicePixelRatio).round(),
        gaplessPlayback: true,
      );
    }
    final l10n = AppLocalizations.of(context)!;
    return _buildFallbackIcon(context, cs, l10n);
  }

  Widget _buildFallbackIcon(BuildContext context, ColorScheme cs, AppLocalizations l10n) {
    final tt = Theme.of(context).textTheme;
    final icon = iconForType(resource.type);
    final label = resource.type == ResourceType.kiwix ? l10n.thumbnailWikiLabel : null;
    return Container(
      color: cs.surfaceContainerHighest,
      child: Center(
        child: label != null
            ? Text(label, style: tt.labelSmall?.copyWith(fontWeight: AppSpacing.weightStrong, color: cs.onSurfaceVariant, letterSpacing: 1))
            : Icon(icon, size: size * 0.45, color: cs.onSurfaceVariant),
      ),
    );
  }

}

/// A card showing a resource with a large thumbnail, a type badge overlay, a
/// metadata row (size / duration / pages), and an optional "Ready" chip.
///
/// The card is const-friendly and receives its data as primitives so both
/// [ResourceModel] and [CourseResource] callers can use it. Tapping calls
/// [onTap]; pass `null` to disable.
class ResourceCard extends StatelessWidget {
  /// The resource id, used for the thumbnail URL and the Ready check.
  final String resourceId;

  final String title;

  /// The resource type, which drives the badge and metadata fields shown.
  final ResourceType type;

  /// The file size in bytes (0 hides the size segment).
  final int fileSize;

  /// The page count for PDFs (0 hides the pages segment).
  final int pageCount;

  /// The duration in seconds for videos (0 hides the duration segment).
  final int durationSeconds;

  final bool isReady;

  /// An optional subtitle shown under the title (e.g. course progress state).
  final String? subtitle;

  /// An optional trailing widget (e.g. download/bookmark actions).
  final Widget? trailing;

  /// The card background colour; defaults to the theme card colour.
  final Color? backgroundColor;

  /// An opacity applied to the whole card (e.g. dimmed while locked).
  final double opacity;

  /// Called when the card is tapped; `null` disables the tap.
  final VoidCallback? onTap;

  const ResourceCard({
    super.key,
    required this.resourceId,
    required this.title,
    required this.type,
    this.fileSize = 0,
    this.pageCount = 0,
    this.durationSeconds = 0,
    this.isReady = false,
    this.subtitle,
    this.trailing,
    this.backgroundColor,
    this.opacity = 1,
    this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final l10n = AppLocalizations.of(context)!;
    final tt = Theme.of(context).textTheme;
    final content = InkWell(
      onTap: onTap,
      child: Padding(
        padding: const EdgeInsets.all(AppSpacing.md),
        child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          _buildThumbnailWithBadge(),
          const SizedBox(width: AppSpacing.md),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(title,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: tt.titleSmall?.copyWith(color: cs.onSurface)),
                if (subtitle != null) ...[
                  const SizedBox(height: AppSpacing.xs),
                  Text(subtitle!,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant)),
                ],
                const SizedBox(height: AppSpacing.sm),
                _buildMetadataRow(tt, cs, l10n),
                if (isReady) ...[
                  const SizedBox(height: AppSpacing.sm),
                  _buildReadyChip(tt, l10n),
                ],
              ],
            ),
          ),
          if (trailing != null) ...[
            const SizedBox(width: AppSpacing.sm),
            trailing!,
          ],
        ],
        ),
      ),
    );
    // ponytail: full-opacity cards skip the Opacity layer entirely.
    return Card(
      margin: EdgeInsets.zero,
      color: backgroundColor,
      clipBehavior: Clip.antiAlias,
      child: opacity == 1 ? content : Opacity(opacity: opacity, child: content),
    );
  }

  Widget _buildThumbnailWithBadge() {
    return Stack(
      children: [
        ResourceThumbnail.forCard(
          id: resourceId,
          title: title,
          type: type,
        ),
        if (_badgeLabel(type) != null)
          Positioned(
            top: AppSpacing.xs,
            left: AppSpacing.xs,
            child: _TypeBadge(label: _badgeLabel(type)!, type: type),
          ),
      ],
    );
  }

  /// Returns the badge label for [type], or `null` for kiwix (no coloured
  /// badge: the thumbnail already shows the "WIKI" fallback label).
  /// Labels are English type markers by design, not translatable strings.
  static String? _badgeLabel(ResourceType type) {
    switch (type) {
      case ResourceType.videos:
        return 'VIDEO';
      case ResourceType.textbook:
      case ResourceType.notes:
      case ResourceType.pyq:
      case ResourceType.pastPaper:
        return 'PDF';
      case ResourceType.quiz:
        return 'INTERACTIVE';
      case ResourceType.kiwix:
        return null;
    }
  }

  Widget _buildMetadataRow(TextTheme tt, ColorScheme cs, AppLocalizations l10n) {
    final parts = <String>[
      if (fileSize > 0) _formatBytes(fileSize, l10n),
      if (type == ResourceType.videos && durationSeconds > 0)
        _formatDuration(durationSeconds),
      if (_isPdfType(type) && pageCount > 0) l10n.cardPages(pageCount),
    ];
    if (parts.isEmpty) return const SizedBox.shrink();
    return Text(parts.join(' \u00B7 '),
        maxLines: 1,
        overflow: TextOverflow.ellipsis,
        style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant));
  }

  bool _isPdfType(ResourceType type) {
    switch (type) {
      case ResourceType.textbook:
      case ResourceType.notes:
      case ResourceType.pyq:
      case ResourceType.pastPaper:
        return true;
      case ResourceType.videos:
      case ResourceType.quiz:
      case ResourceType.kiwix:
        return false;
    }
  }

  Widget _buildReadyChip(TextTheme tt, AppLocalizations l10n) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: AppSpacing.sm, vertical: AppSpacing.xs),
      decoration: BoxDecoration(
        color: LuminaColors.badgeInteractiveBg,
        borderRadius: BorderRadius.circular(AppSpacing.radiusFull),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          const Icon(Icons.check_circle_rounded, size: 14, color: LuminaColors.badgeInteractive),
          const SizedBox(width: AppSpacing.xs),
          Text(l10n.cardReady,
              style: tt.labelSmall?.copyWith(
                  color: LuminaColors.badgeInteractive,
                  fontWeight: AppSpacing.weightStrong)),
        ],
      ),
    );
  }
}

/// The small coloured type-marker chip overlaid on a [ResourceCard] thumbnail.
class _TypeBadge extends StatelessWidget {
  final String label;
  final ResourceType type;

  const _TypeBadge({required this.label, required this.type});

  @override
  Widget build(BuildContext context) {
    final tt = Theme.of(context).textTheme;
    final (bg, fg) = switch (type) {
      ResourceType.videos => (LuminaColors.badgeVideoBg, LuminaColors.badgeVideo),
      ResourceType.quiz => (LuminaColors.badgeInteractiveBg, LuminaColors.badgeInteractive),
      _ => (LuminaColors.badgePdfBg, LuminaColors.badgePdf),
    };
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: AppSpacing.xs, vertical: AppSpacing.xs),
      decoration: BoxDecoration(
        color: bg,
        borderRadius: BorderRadius.circular(AppSpacing.radiusSm),
      ),
      child: Text(label,
          style: tt.labelSmall?.copyWith(
              color: fg,
              fontWeight: AppSpacing.weightStrong,
              letterSpacing: 1)),
    );
  }
}

/// Formats [bytes] as a human-readable size string ("12.5 MB", "1.2 GB").
/// Unit ARB keys carry a leading space, so no literal separator is added.
String _formatBytes(int bytes, AppLocalizations l10n) {
  if (bytes < 1024 * 1024) {
    return '${(bytes / 1024).toStringAsFixed(1)}${l10n.unitKilobytes}';
  }
  if (bytes < 1024 * 1024 * 1024) {
    return '${(bytes / (1024 * 1024)).toStringAsFixed(1)}${l10n.unitMegabytes}';
  }
  return '${(bytes / (1024 * 1024 * 1024)).toStringAsFixed(1)}${l10n.unitGigabytes}';
}

/// Formats [seconds] as "4:32" or "1:02:05".
String _formatDuration(int seconds) {
  final h = seconds ~/ 3600;
  final m = (seconds % 3600) ~/ 60;
  final s = seconds % 60;
  final ss = s.toString().padLeft(2, '0');
  if (h > 0) return '$h:${m.toString().padLeft(2, '0')}:$ss';
  return '$m:$ss';
}
