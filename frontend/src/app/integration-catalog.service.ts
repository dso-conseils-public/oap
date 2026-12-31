import { HttpClient } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';
import { map, Observable, shareReplay } from 'rxjs';
import { InventoryTarget, isRecord } from './inventory.service';

export interface ObjectField {
  name: string;
  type: 'string' | 'number' | 'boolean' | 'datetime' | 'object' | 'array';
  label?: string | null;
}

export interface ObjectRelation {
  name: string;
  object_type: string;
  field: string;
}

export interface ObjectTypeDefinition {
  id: string;
  name: string;
  fields: ObjectField[];
  filters: string[];
  created_field: string | null;
  updated_field?: string | null;
  deleted_field?: string | null;
  relations: ObjectRelation[];
}

export interface InstanceField {
  name: string;
  type: 'text' | 'password' | 'number';
  label: string;
  hint?: string | null;
}

export interface PackageSettingField {
  name: string;
  type: 'integer';
  label: string;
  minimum: number;
  maximum: number;
  default: number;
}

export interface IntegrationModel {
  manifest_version: 1;
  id: string;
  version: string;
  name: string;
  icon: string;
  description: string;
  package_api: 1 | 2 | null;
  object_types: ObjectTypeDefinition[];
  default_imports?: { object_type: string; path: string }[];
  instance_fields?: InstanceField[] | null;
  connection_test?: 'before_save' | 'after_save';
  instance_defaults?: boolean;
  settings_fields?: PackageSettingField[] | null;
}

export interface InventoryDefinition {
  model: IntegrationModel;
  definition: ObjectTypeDefinition;
  target: InventoryTarget;
}

const fieldTypes = new Set(['string', 'number', 'boolean', 'datetime', 'object', 'array']);
const fieldName = /^[A-Za-z_][A-Za-z0-9_]*$/;
const typeId = /^[a-z][a-z0-9_]*$/;

function parseObjectType(value: unknown): ObjectTypeDefinition {
  if (!isRecord(value) || typeof value['id'] !== 'string' || !typeId.test(value['id']) ||
      typeof value['name'] !== 'string' || !value['name'] ||
      !Array.isArray(value['fields']) || !value['fields'].every((field: unknown): field is ObjectField =>
        isRecord(field) && typeof field['name'] === 'string' && fieldName.test(field['name']) &&
        typeof field['type'] === 'string' && fieldTypes.has(field['type']) &&
        (field['label'] == null || (typeof field['label'] === 'string' && !!field['label']))) ||
      !Array.isArray(value['filters']) || !value['filters'].every((field: unknown) => typeof field === 'string') ||
      !(value['created_field'] == null || typeof value['created_field'] === 'string') ||
      !(value['updated_field'] == null || typeof value['updated_field'] === 'string') ||
      !(value['deleted_field'] == null || typeof value['deleted_field'] === 'string') ||
      !Array.isArray(value['relations']) || !value['relations'].every((relation: unknown): relation is ObjectRelation =>
        isRecord(relation) && typeof relation['name'] === 'string' && fieldName.test(relation['name']) &&
        typeof relation['object_type'] === 'string' && typeId.test(relation['object_type']) &&
        typeof relation['field'] === 'string' && relation['field'].split('.').every(part => fieldName.test(part)))) {
    throw new Error('Types d’objets du catalogue invalides.');
  }
  const fields = value['fields'];
  const filters: string[] = value['filters'];
  const relations = value['relations'];
  if (new Set(fields.map(field => field.name)).size !== fields.length ||
      new Set(filters).size !== filters.length ||
      new Set(relations.map(relation => relation.name)).size !== relations.length ||
      filters.some(name => !fields.some(field => field.name === name && field.type === 'string')) ||
      ['created_field', 'updated_field', 'deleted_field'].some(key => value[key] != null &&
        !fields.some(field => field.name === value[key] && field.type === 'datetime'))) {
    throw new Error('Déclaration d’inventaire incohérente.');
  }
  return {
    id: value['id'], name: value['name'], fields, filters,
    created_field: value['created_field'] ?? null,
    updated_field: value['updated_field'] ?? null, deleted_field: value['deleted_field'] ?? null, relations,
  };
}

function parseModel(value: unknown): IntegrationModel {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new Error('Réponse du catalogue d’intégrations invalide.');
  }
  const model = value as Record<string, unknown>;
  if (
    model['manifest_version'] !== 1
    || typeof model['id'] !== 'string' || !/^[a-z][a-z0-9-]*$/.test(model['id'])
    || typeof model['version'] !== 'string'
    || typeof model['name'] !== 'string'
    || typeof model['icon'] !== 'string'
    || typeof model['description'] !== 'string'
    || !(model['package_api'] == null || model['package_api'] === 1 || model['package_api'] === 2)
    || !Array.isArray(model['object_types'])
  ) {
    throw new Error('Réponse du catalogue d’intégrations invalide.');
  }
  const objectTypes = model['object_types'].map(parseObjectType);
  const sources = model['default_imports'] ?? [];
  if (!Array.isArray(sources) || !sources.every((item: unknown) =>
    isRecord(item) && typeof item['object_type'] === 'string' && typeof item['path'] === 'string' && item['path'].startsWith('/'))) {
    throw new Error('Chemins d’inventaire du catalogue invalides.');
  }
  const instanceFields: unknown = model['instance_fields'];
  if (instanceFields != null && (!Array.isArray(instanceFields) || model['package_api'] == null ||
      !instanceFields.every((f: unknown): f is InstanceField => isRecord(f) &&
        typeof f['name'] === 'string' && /^[a-z][a-z0-9_]*$/.test(f['name']) &&
        !['name', 'account_key', 'constructor', 'prototype'].includes(f['name']) &&
        typeof f['label'] === 'string' && !!f['label'] &&
        (f['type'] === 'text' || f['type'] === 'password' || f['type'] === 'number') &&
        (f['hint'] == null || typeof f['hint'] === 'string')) ||
      new Set(instanceFields.map(f => f.name)).size !== instanceFields.length)) {
    throw new Error('Déclaration des champs d’instance invalide.');
  }
  const connectionTest = model['connection_test'] ?? 'before_save';
  const settingFields: unknown = model['settings_fields'];
  if ((model['instance_defaults'] != null && typeof model['instance_defaults'] !== 'boolean') ||
      (connectionTest !== 'before_save' && connectionTest !== 'after_save') ||
      (connectionTest === 'after_save' && instanceFields == null) ||
      (settingFields != null && (!Array.isArray(settingFields) || !settingFields.length ||
        !settingFields.every((f: unknown): f is PackageSettingField => isRecord(f) &&
          typeof f['name'] === 'string' && /^[a-z][a-z0-9_]*$/.test(f['name']) &&
          !['constructor', 'prototype'].includes(f['name']) &&
          typeof f['label'] === 'string' && !!f['label'] && f['type'] === 'integer' &&
          typeof f['minimum'] === 'number' && Number.isSafeInteger(f['minimum']) &&
          typeof f['maximum'] === 'number' && Number.isSafeInteger(f['maximum']) &&
          typeof f['default'] === 'number' && Number.isSafeInteger(f['default']) &&
          f['minimum'] <= f['default'] && f['default'] <= f['maximum']) ||
        new Set(settingFields.map(f => f.name)).size !== settingFields.length))) {
    throw new Error('Configuration du package invalide.');
  }
  const ids = new Set(objectTypes.map(type => type.id));
  if (ids.size !== objectTypes.length ||
      objectTypes.some(type => type.relations.some(relation => !ids.has(relation.object_type)))) {
    throw new Error('Relations du catalogue invalides.');
  }
  return {
    manifest_version: 1,
    id: model['id'],
    version: model['version'],
    name: model['name'],
    icon: model['icon'],
    description: model['description'],
    package_api: model['package_api'] ?? null,
    object_types: objectTypes,
    default_imports: sources.map(({ object_type, path }) => ({ object_type, path })),
    instance_fields: instanceFields ?? null,
    connection_test: connectionTest === 'after_save' ? 'after_save' : 'before_save',
    instance_defaults: model['instance_defaults'] === true,
    settings_fields: settingFields ?? null,
  };
}

@Injectable({ providedIn: 'root' })
export class IntegrationCatalogService {
  private readonly http = inject(HttpClient);
  private readonly models = this.http.get<unknown>('/integrations/models').pipe(
    map(response => {
      if (!Array.isArray(response)) throw new Error('Réponse du catalogue d’intégrations invalide.');
      const models = response.map(parseModel);
      if (new Set(models.map(model => model.id)).size !== models.length) {
        throw new Error('Intégrations dupliquées dans le catalogue.');
      }
      return models;
    }),
    shareReplay({ bufferSize: 1, refCount: true }),
  );

  list(): Observable<IntegrationModel[]> {
    return this.models;
  }

  inventory(integration: string, type: string): Observable<InventoryDefinition> {
    return this.list().pipe(map(models => {
      const model = models.find(model => model.id === integration && model.package_api != null);
      const definition = model?.object_types.find(item => item.id === type);
      if (!model || !definition) throw new Error('Cet inventaire n’est pas déclaré par un package installé.');
      return { model, definition, target: { integration, type } };
    }));
  }
}
