import { IntegrationModel, ObjectTypeDefinition } from './integration-catalog.service';

function objectType(id: string, name: string, changes: Partial<ObjectTypeDefinition> = {}): ObjectTypeDefinition {
  return { id, name, fields: [], filters: [], created_field: null, relations: [], ...changes };
}

export const inventoryModels: IntegrationModel[] = [
  {
    manifest_version: 1, package_api: 1, id: 'vra', version: '0.4.0',
    name: 'VMware Aria Automation', icon: 'vRA', description: 'Gérer les connexions vRA',
    object_types: [
      objectType('deployment', 'Déploiements', {
        fields: [{ name: 'resources', type: 'array' }],
        relations: [{ name: 'resources', object_type: 'resource', field: 'deployment.id' }],
      }),
      objectType('resource', 'Ressources', { fields: [{ name: 'deployment', type: 'object' }] }),
    ],
  },
  {
    manifest_version: 1, package_api: 1, id: 'lab', version: '1.0.0',
    name: 'Laboratoire', icon: 'LAB', description: 'Inventaire de test',
    object_types: [
      objectType('asset', 'Équipements', {
        fields: [
          { name: 'phase', type: 'string', label: 'État' },
          { name: 'installed', type: 'datetime', label: 'Installation' },
          { name: 'modified', type: 'datetime', label: 'Modification' },
          { name: 'group', type: 'object', label: 'Groupe' },
        ],
        filters: ['phase'], created_field: 'installed', updated_field: 'modified',
      }),
      objectType('group', 'Groupes', {
        fields: [{ name: 'members', type: 'array', label: 'Équipements du groupe' }],
        relations: [{ name: 'members', object_type: 'asset', field: 'group.id' }],
      }),
    ],
  },
];
