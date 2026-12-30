import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_screenutil/flutter_screenutil.dart';

import '../../../core/constants/app_spacing.dart';
import '../../../core/network/api_client.dart';
import '../../../core/network/remote_credentials.dart';
import '../../../l10n/app_localizations.dart';

/// Stable Worker origin used for pairing when the hub is not on this LAN.
///
/// Remote devices with no saved credentials cannot discover the hub; the
/// rendezvous Worker proxies `/remote/pair` to the current tunnel, so pairing
/// works away from the hub as long as the admin issued a code.
const String _rendezvousFallbackUrl = String.fromEnvironment(
  'LUMINA_RENDEZVOUS_URL',
  defaultValue: 'https://lumina-rendezvous.rvit25bcs034-rvitm.workers.dev',
);

/// Dialog that exchanges a teacher-issued pairing code for remote credentials.
///
/// Tries the local hub connection first and falls back to the rendezvous
/// Worker, so a phone without LAN access can still pair. Once saved, the
/// connection manager can reach the hub through the stable Worker proxy.
class RemotePairDialog extends StatefulWidget {
  const RemotePairDialog({super.key});

  @override
  State<RemotePairDialog> createState() => _RemotePairDialogState();
}

class _RemotePairDialogState extends State<RemotePairDialog> {
  final _codeController = TextEditingController();
  final _nameController = TextEditingController();
  bool _busy = false;
  String? _error;

  @override
  void dispose() {
    _codeController.dispose();
    _nameController.dispose();
    super.dispose();
  }

  Future<void> _pair() async {
    final l10n = AppLocalizations.of(context)!;
    final code = _codeController.text.trim().toUpperCase();
    if (code.length < 4) {
      setState(() => _error = l10n.remotePairFailed);
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final payload = {
        'code': code,
        'device_name': _nameController.text.trim(),
      };
      Map<String, dynamic>? data;
      try {
        final response = await ApiClient.post<Map<String, dynamic>>(
          '/remote/pair',
          data: payload,
        );
        data = response.data;
      } catch (_) {
        data = null;
      }
      data ??= await _pairViaRendezvous(payload);
      if (data == null) throw StateError('empty pairing response');
      final schoolId = data['school_id'];
      final deviceId = data['device_id'];
      final deviceKey = data['device_key'];
      final rendezvousUrl = data['rendezvous_url'];
      if (schoolId is! String || deviceId is! String || deviceKey is! String) {
        throw StateError('incomplete pairing response');
      }
      if (rendezvousUrl is! String || rendezvousUrl.isEmpty) {
        if (!mounted) return;
        setState(() {
          _busy = false;
          _error = l10n.remotePairNotConfigured;
        });
        return;
      }
      await RemoteCredentials(
        schoolId: schoolId,
        deviceId: deviceId,
        deviceKey: deviceKey,
        rendezvousUrl: rendezvousUrl,
      ).save();
      // The manager may have cached "no pairing" earlier in this session.
      ApiClient.reloadRemoteCredentials();
      if (mounted) Navigator.of(context).pop(true);
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _error = l10n.remotePairFailed;
      });
    }
  }

  /// Redeems a pairing code through the stable Worker proxy when the hub is
  /// not reachable on the local network. Uses platform TLS trust because the
  /// Worker presents a public certificate.
  Future<Map<String, dynamic>?> _pairViaRendezvous(
    Map<String, dynamic> payload,
  ) async {
    final client = HttpClient()
      ..connectionTimeout = const Duration(seconds: 8);
    try {
      final uri = Uri.parse('$_rendezvousFallbackUrl/remote/pair');
      final request = await client
          .postUrl(uri)
          .timeout(const Duration(seconds: 10));
      request.headers.contentType = ContentType.json;
      request.write(jsonEncode(payload));
      final response = await request
          .close()
          .timeout(const Duration(seconds: 15));
      final body = await response.transform(utf8.decoder).join();
      if (response.statusCode != 200) return null;
      final decoded = jsonDecode(body);
      return decoded is Map<String, dynamic> ? decoded : null;
    } catch (_) {
      return null;
    } finally {
      client.close(force: true);
    }
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    final l10n = AppLocalizations.of(context)!;
    return AlertDialog(
      title: Text(l10n.remotePairTitle),
      content: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              l10n.remotePairHelp,
              style: tt.bodyMedium?.copyWith(color: cs.onSurfaceVariant),
            ),
            SizedBox(height: AppSpacing.lg.h),
            TextField(
              controller: _codeController,
              autofocus: true,
              enabled: !_busy,
              maxLength: 6,
              textCapitalization: TextCapitalization.characters,
              decoration: InputDecoration(
                labelText: l10n.remotePairCodeLabel,
                hintText: l10n.remotePairCodeHint,
                counterText: '',
              ),
            ),
            SizedBox(height: AppSpacing.md.h),
            TextField(
              controller: _nameController,
              enabled: !_busy,
              maxLength: 80,
              decoration: InputDecoration(
                labelText: l10n.remotePairDeviceLabel,
                hintText: l10n.remotePairDeviceHint,
                counterText: '',
              ),
            ),
            if (_error != null) ...[
              SizedBox(height: AppSpacing.md.h),
              Text(
                _error!,
                style: tt.bodySmall?.copyWith(color: cs.error),
              ),
            ],
          ],
        ),
      ),
      actions: [
        TextButton(
          onPressed: _busy ? null : () => Navigator.of(context).pop(false),
          child: Text(l10n.buttonCancel),
        ),
        FilledButton(
          onPressed: _busy ? null : _pair,
          child: _busy
              ? SizedBox(
                  width: AppSpacing.lg.w,
                  height: AppSpacing.lg.w,
                  child: const CircularProgressIndicator(strokeWidth: 2),
                )
              : Text(l10n.remotePairAction),
        ),
      ],
    );
  }
}
