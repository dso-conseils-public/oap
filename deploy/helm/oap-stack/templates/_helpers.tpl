{{- define "oap.name" -}}
{{- if gt (len .Release.Name) 40 }}{{ fail "Release names must not exceed 40 characters" }}{{ end -}}
{{- .Release.Name -}}
{{- end -}}

{{- define "oap.labels" -}}
app.kubernetes.io/part-of: oap-stack
app.kubernetes.io/instance: {{ .Release.Name | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service | quote }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | quote }}
{{- end -}}

{{- define "oap.hookAnnotations" -}}
helm.sh/hook: pre-install,pre-upgrade
helm.sh/hook-weight: {{ . | quote }}
helm.sh/hook-delete-policy: before-hook-creation,hook-succeeded
{{- end -}}

{{- define "oap.retained" -}}
helm.sh/resource-policy: keep
{{- end -}}

{{- define "oap.selector" -}}
app.kubernetes.io/instance: {{ .root.Release.Name | quote }}
app.kubernetes.io/component: {{ .component | quote }}
{{- end -}}

{{- define "oap.image" -}}
{{- $image := index .root.Values.images .component -}}
{{- if $image.digest -}}
{{- printf "%s@%s" $image.repository $image.digest -}}
{{- else -}}
{{- printf "%s:%s" $image.repository (required "Every image requires a tag or digest" $image.tag) -}}
{{- end -}}
{{- end -}}

{{- define "oap.databaseHost" -}}
{{- if eq .root.Values.postgresql.mode "bundled" -}}
{{- printf "%s-postgresql" (include "oap.name" .root) -}}
{{- else -}}
{{- required (printf "%s.database.host is required for external PostgreSQL" .component) (index .root.Values .component).database.host -}}
{{- end -}}
{{- end -}}

{{- define "oap.secretName" -}}
{{- $existing := index .root.Values.secrets.kubernetes (printf "%sExistingSecret" .component) -}}
{{- default (printf "%s-%s-secrets" (include "oap.name" .root) .component) $existing -}}
{{- end -}}

{{- define "oap.postgresOapSecret" -}}
{{- default (printf "%s-postgres-oap" (include "oap.name" .)) .Values.postgresql.existingAdminSecret -}}
{{- end -}}

{{- define "oap.claim" -}}
{{- default (printf "%s-postgres-data" (include "oap.name" .)) .Values.postgresql.persistence.existingClaim -}}
{{- end -}}

{{- define "oap.validate" -}}
{{- if hasKey .Values.integrations "vra" -}}
{{- fail "vra is built into OAP and cannot be supplied as an external package" -}}
{{- end -}}
{{- $state := lookup "v1" "ConfigMap" .Release.Namespace (printf "%s-installation" (include "oap.name" .)) -}}
{{- if $state -}}
{{- if or (ne $state.data.tenant .Values.tenant) (ne $state.data.mode .Values.mode) (ne $state.data.postgresqlMode .Values.postgresql.mode) -}}
{{- fail "tenant, mode and postgresql.mode cannot change in-place; use a separate release or a deliberate migration" -}}
{{- end -}}

{{- end -}}
{{- if .Values.ingress.enabled -}}
{{- $_ := required "ingress.host is required" .Values.ingress.host -}}
{{- $_ := required "ingress.tlsSecretName is required: OAP uses secure cookies" .Values.ingress.tlsSecretName -}}
{{- end -}}
{{- if and (eq .Values.postgresql.mode "external") (eq .Values.secrets.provider "kubernetes") -}}
{{- $_ := required "External PostgreSQL requires secrets.kubernetes.oapExistingSecret" .Values.secrets.kubernetes.oapExistingSecret -}}
{{- if eq .Values.mode "mock" -}}
{{- $_ := required "External PostgreSQL in mock mode requires secrets.kubernetes.mockExistingSecret" .Values.secrets.kubernetes.mockExistingSecret -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "oap.packageInitContainers" -}}
{{- range $id := keys .packages | sortAlpha }}
- name: {{ printf "package-%s" $id | trunc 52 | trimSuffix "-" }}-{{ sha256sum $id | trunc 8 }}
  image: {{ (index $.packages $id).image | quote }}
  imagePullPolicy: IfNotPresent
  securityContext:
    {{- include "oap.securityContext" $ | nindent 4 }}
  command: ["/bin/sh", "-ec"]
  args:
    - |
      mkdir -p /packages/{{ replace "-" "_" $id }} /dependencies/{{ $id }}
      cp -R /integration/. /packages/{{ replace "-" "_" $id }}/
      cp -R /dependencies-source/. /dependencies/{{ $id }}/
  volumeMounts:
    - name: integration-packages
      mountPath: /packages
    - name: integration-dependencies
      mountPath: /dependencies
{{- end }}
{{- end -}}

{{- define "oap.securityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: ["ALL"]
{{- end -}}

{{- define "oap.podSecurity" -}}
runAsNonRoot: true
runAsUser: 10001
runAsGroup: 10001
fsGroup: 10001
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- define "oap.mounts" -}}
- name: tmp
  mountPath: /tmp
{{- $database := (index .root.Values .component).database }}
{{- if and (eq .root.Values.postgresql.mode "external") $database.caSecret }}
- name: database-ca
  mountPath: /etc/postgresql/tls
  readOnly: true
{{- end }}
{{- end -}}

{{- define "oap.volumes" -}}
- name: tmp
  emptyDir: {}
{{- $database := (index .root.Values .component).database }}
{{- if and (eq .root.Values.postgresql.mode "external") $database.caSecret }}
- name: database-ca
  secret:
    secretName: {{ $database.caSecret }}
    defaultMode: 0440
{{- end }}
{{- end -}}

