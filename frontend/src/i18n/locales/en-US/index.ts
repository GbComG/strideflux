import type { Messages } from '../../types';
import common from './common';
import activities from './activities';
import sources from './sources';
import dashboard from './dashboard';
import onboarding from './onboarding';
import data from './data';
import agent from './agent';
import settings from './settings';
import activitiesMore from './activitiesMore';
import misc from './misc';
import analysis from './analysis';

const enUS: Messages = {
  ...common,
  ...activities,
  ...sources,
  ...dashboard,
  ...onboarding,
  ...data,
  ...agent,
  ...settings,
  ...activitiesMore,
  ...misc,
  ...analysis,
};

export default enUS;
