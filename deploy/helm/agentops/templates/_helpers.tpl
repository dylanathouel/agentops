{{- define "agentops.fullname" -}}
{{- printf "%s" .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "agentops.labels" -}}
app.kubernetes.io/name: agentops
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "agentops.selector" -}}
app.kubernetes.io/name: agentops
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "agentops.image" -}}
{{ .Values.image.repository }}:{{ .Values.image.tag }}
{{- end -}}

{{/* Settings + secrets, the same for every container of the app. */}}
{{- define "agentops.envFrom" -}}
- configMapRef:
    name: {{ include "agentops.fullname" . }}-config
{{- if .Values.postgres.enabled }}
- secretRef:
    name: {{ include "agentops.fullname" . }}-db
{{- end }}
{{- if .Values.secrets.existingSecret }}
- secretRef:
    name: {{ .Values.secrets.existingSecret }}
    optional: true
{{- end }}
{{- end -}}

{{/* Hardened defaults: non-root, no privilege escalation, read-only root fs. */}}
{{- define "agentops.podSecurityContext" -}}
runAsNonRoot: true
runAsUser: 10001
runAsGroup: 10001
fsGroup: 10001
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- define "agentops.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: ["ALL"]
{{- end -}}

{{/* Waits for Postgres, so the app does not crash-loop while it starts. */}}
{{- define "agentops.waitForDb" -}}
- name: wait-for-db
  image: {{ include "agentops.image" . }}
  imagePullPolicy: {{ .Values.image.pullPolicy }}
  command: ["python", "-m", "agentops.db.wait_for_db", "180"]
  envFrom:
    {{- include "agentops.envFrom" . | nindent 4 }}
  securityContext:
    {{- include "agentops.containerSecurityContext" . | nindent 4 }}
  resources:
    requests: {cpu: 10m, memory: 64Mi}
    limits: {cpu: 200m, memory: 128Mi}
{{- end -}}
